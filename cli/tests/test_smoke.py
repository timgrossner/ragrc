#!/usr/bin/env python3
"""Loopback smoke test for ragrc against a tiny Data2G host."""
import os
import socket
import subprocess
import threading
import unittest


class CliSmokeTest(unittest.TestCase):
    def test_listen_mode_stays_up_after_sending_and_prints_replies(self):
        import select
        import time

        binary = os.environ.get("RAGRC_BINARY", "ragrc")
        if not os.path.isfile(binary):
            binary = os.path.abspath(binary)
        command_listener = socket.socket()
        kiss_listener = socket.socket()
        rig_listener = socket.socket()
        for listener in (command_listener, kiss_listener, rig_listener):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(8)
        command_port = command_listener.getsockname()[1]
        kiss_port = kiss_listener.getsockname()[1]
        rig_port = rig_listener.getsockname()[1]
        transmitted = threading.Event()
        tuned = threading.Event()
        failures = []
        connections = []
        reply = "hello from net"
        rig_lines = []

        def call_bytes(call):
            codes = [ord(c) - ord("A") + 1 if "A" <= c <= "Z" else ord(c) - ord("0") + 27
                     for c in call]
            codes.append(0)
            while len(codes) % 3:
                codes.append(0)
            result = bytearray()
            for i in range(0, len(codes), 3):
                word = (codes[i] * 40 + codes[i + 1]) * 40 + codes[i + 2]
                result.extend(word.to_bytes(2, "big"))
            return bytes(result)

        def kiss_encode(port, payload):
            wire = bytearray((0xC0, port << 4))
            for byte in payload:
                if byte == 0xC0:
                    wire.extend((0xDB, 0xDC))
                elif byte == 0xDB:
                    wire.extend((0xDB, 0xDD))
                else:
                    wire.append(byte)
            wire.append(0xC0)
            return bytes(wire)

        def command_host():
            try:
                conn, _ = command_listener.accept()
                connections.append(conn)
                conn.settimeout(0.2)
                buffer = b""
                while not transmitted.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return
                    buffer += chunk
                    while b"\r" in buffer:
                        line, buffer = buffer.split(b"\r", 1)
                        command = line.decode("ascii", errors="replace")
                        if command.startswith("BCAST OPEN "):
                            response = b"BCAST PORT 2\r"
                        elif command == "MODES":
                            response = b"MODE qpsk-r1/3 1200 76 64 1.78 74.36\rOK\r"
                        elif command == "TIMEOUT":
                            response = b"TIMEOUT 300.0\r"
                        elif command == "TXPOWER":
                            response = b"TXPOWER 0.0\r"
                        else:
                            response = b"OK\r"
                        conn.sendall(response)
            except Exception as exc:
                failures.append(exc)

        def kiss_host():
            try:
                conn, _ = kiss_listener.accept()
                connections.append(conn)
                conn.settimeout(0.2)
                buffer = bytearray()
                in_frame = False
                escaped = False
                while not transmitted.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return
                    for byte in chunk:
                        if byte == 0xC0:
                            if in_frame and len(buffer) >= 3:
                                command = buffer[0] & 0x0F
                                payload = bytes(buffer[1:])
                                if command == 0x0C and len(payload) >= 2:
                                    inner = (call_bytes("AG7EW") + (1).to_bytes(3, "big") +
                                             int(time.time()).to_bytes(4, "big") + bytes((0x0F,)) + reply.encode())
                                    record = bytes((0x10, len(inner))) + inner
                                    conn.sendall(kiss_encode(2, bytes((0xA0,)) + record))
                                    conn.sendall(bytes((0xC0, buffer[0], payload[0], payload[1], 0xC0)))
                                    transmitted.set()
                            buffer.clear()
                            in_frame = True
                            escaped = False
                        elif in_frame and escaped:
                            escaped = False
                            buffer.append(0xC0 if byte == 0xDC else 0xDB if byte == 0xDD else byte)
                        elif in_frame and byte == 0xDB:
                            escaped = True
                        elif in_frame:
                            buffer.append(byte)
            except Exception as exc:
                failures.append(exc)

        def rig_host():
            try:
                current_frequency = 7110000
                while True:
                    conn, _ = rig_listener.accept()
                    connections.append(conn)
                    conn.settimeout(0.2)
                    buffer = b""
                    while True:
                        try:
                            chunk = conn.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            break
                        buffer += chunk
                        while b"\n" in buffer:
                            line, buffer = buffer.split(b"\n", 1)
                            command = line.decode("ascii", errors="replace")
                            rig_lines.append(command)
                            if command == "\\chk_vfo":
                                conn.sendall(b"0\n")
                            elif command == "f":
                                conn.sendall(f"{current_frequency}\n".encode())
                            elif command.startswith("F "):
                                current_frequency = int(command.split()[1])
                                conn.sendall(b"RPRT 0\n")
                                tuned.set()
                                break
                        # Keep reading this rigctld connection until the CLI closes it.
                    conn.close()
            except Exception as exc:
                failures.append(exc)

        workers = [threading.Thread(target=command_host, daemon=True),
                   threading.Thread(target=kiss_host, daemon=True),
                   threading.Thread(target=rig_host, daemon=True)]
        for worker in workers:
            worker.start()
        proc = subprocess.Popen(
            [binary, "--host", "127.0.0.1", "--kiss-port", str(kiss_port),
             "--command-port", str(command_port), "--call", "N0CALL", "--listen",
             "--once", "outbound test", "--rig-host", "127.0.0.1", "--rig-port", str(rig_port)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0,
        )
        output = ""
        deadline = time.monotonic() + 10
        try:
            while time.monotonic() < deadline and reply not in output:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertTrue(transmitted.is_set(), "CLI did not transmit its initial message: " + output)
            self.assertIn(reply, output, output + proc.stderr.read() if proc.poll() is not None else output)
            self.assertIn("N0CALL - 7.110>>", output, output)
            self.assertIsNone(proc.poll(), "listen mode exited after sending")
            proc.stdin.write(b"/frequency 14.100.00\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and "N0CALL - 14.100>>" not in output:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertTrue(tuned.is_set(), "CLI did not tune the simulated rig: " + repr(rig_lines))
            self.assertIn("F 14100000", rig_lines, repr(rig_lines))
            self.assertIn("14.100", output, output)
            self.assertIn("N0CALL - 14.100>>", output, output)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and "F 14100000" not in rig_lines:
                time.sleep(0.05)
            self.assertIn("F 14100000", rig_lines, repr(rig_lines))
            proc.stdin.write(b"/frequency presets\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "40m-2  7.1135 MHz" not in output:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn("Ragtime frequency presets", output, output)
            self.assertIn("40m-2  7.1135 MHz", output, output)
            proc.stdin.write(b"/frequency 40m-2\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and "N0CALL - 7.1135>>" not in output:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn("F 7113500", rig_lines, "output=" + repr(output) + " rig=" + repr(rig_lines))
            self.assertIn("N0CALL - 7.1135>>", output, output)
            self.assertFalse(failures, failures)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()
            for conn in connections:
                conn.close()
            command_listener.close()
            kiss_listener.close()
            rig_listener.close()

    def test_broadcast_message_is_encoded_and_acknowledged(self):
        binary = os.environ.get("RAGRC_BINARY", "ragrc")
        if not os.path.isfile(binary):
            binary = os.path.abspath(binary)
        command_listener = socket.socket()
        kiss_listener = socket.socket()
        for listener in (command_listener, kiss_listener):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(8)
        command_port = command_listener.getsockname()[1]
        kiss_port = kiss_listener.getsockname()[1]
        message = "zzqvwjxqv"
        transmitted = threading.Event()
        failures = []
        connections = []

        def command_host():
            try:
                conn, _ = command_listener.accept()
                connections.append(conn)
                conn.settimeout(0.2)
                buffer = b""
                while not transmitted.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return
                    buffer += chunk
                    while b"\r" in buffer:
                        line, buffer = buffer.split(b"\r", 1)
                        command = line.decode("ascii", errors="replace")
                        if command.startswith("BCAST OPEN "):
                            response = b"BCAST PORT 2\r"
                        elif command == "MODES":
                            response = b"MODE qpsk-r1/3 1200 76 64 1.78 74.36\rOK\r"
                        elif command == "TIMEOUT":
                            response = b"TIMEOUT 300.0\r"
                        elif command == "TXPOWER":
                            response = b"TXPOWER 0.0\r"
                        else:
                            response = b"OK\r"
                        conn.sendall(response)
            except Exception as exc:  # surfaced in the test thread
                failures.append(exc)

        def kiss_host():
            try:
                conn, _ = kiss_listener.accept()
                connections.append(conn)
                conn.settimeout(0.2)
                buffer = bytearray()
                in_frame = False
                escaped = False
                while not transmitted.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return
                    for byte in chunk:
                        if byte == 0xC0:
                            if in_frame and len(buffer) >= 3:
                                command = buffer[0] & 0x0F
                                payload = bytes(buffer[1:])
                                if command == 0x0C and len(payload) >= 3:
                                    data = payload[2:]
                                    if message.encode() in data:
                                        transmitted.set()
                                    ack = bytes((0xC0, buffer[0], payload[0], payload[1], 0xC0))
                                    conn.sendall(ack)
                            buffer.clear()
                            in_frame = True
                            escaped = False
                        elif in_frame and escaped:
                            escaped = False
                            buffer.append(0xC0 if byte == 0xDC else 0xDB if byte == 0xDD else byte)
                        elif in_frame and byte == 0xDB:
                            escaped = True
                        elif in_frame:
                            buffer.append(byte)
            except Exception as exc:
                failures.append(exc)

        workers = [threading.Thread(target=command_host, daemon=True),
                   threading.Thread(target=kiss_host, daemon=True)]
        for worker in workers:
            worker.start()
        proc = subprocess.run(
            [binary, "--host", "127.0.0.1", "--kiss-port", str(kiss_port),
             "--command-port", str(command_port), "--call", "N0CALL", "--once", message],
            text=True, capture_output=True, timeout=12,
        )
        transmitted.wait(1)
        for worker in workers:
            worker.join(timeout=1)
        for conn in connections:
            conn.close()
        command_listener.close()
        kiss_listener.close()
        self.assertFalse(failures, failures)
        self.assertTrue(transmitted.is_set(), "CLI did not transmit the requested text")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Sent", proc.stdout)


if __name__ == "__main__":
    unittest.main()
