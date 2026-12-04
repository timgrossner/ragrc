#!/usr/bin/env python3
"""Loopback smoke test for ragrc against a tiny Data2G host."""
import os
import pty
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
        udp_listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_listener.bind(("127.0.0.1", 0))
        udp_listener.setblocking(False)
        logqso_port = udp_listener.getsockname()[1]
        transmitted = threading.Event()
        tuned = threading.Event()
        readback_confirmed = threading.Event()
        rig_frequency = [7110000]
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
                                    data = payload[2:]
                                    if "outbound test".encode() in data:
                                        transmitted.set()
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
                while True:
                    conn, _ = rig_listener.accept()
                    current_frequency = rig_frequency[0]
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
                                rig_frequency[0] = current_frequency
                                conn.sendall(b"RPRT -5\n" if current_frequency == 7110000 else b"RPRT 0\n")
                                tuned.set()
                                break
                            elif command == "f":
                                conn.sendall(f"{current_frequency}\n".encode())
                                if current_frequency == 7110000:
                                    readback_confirmed.set()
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
             "--once", "outbound test", "--rig-host", "127.0.0.1", "--rig-port", str(rig_port),
             "--logqso-port", str(logqso_port)],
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
            rig_frequency[0] = 14200000
            reads_before_prompt = rig_lines.count("f")
            proc.stdin.write(b"/frequency\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and ("28.066 MHz" not in output or "N0CALL - 14.200>>" not in output):
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn("N0CALL - 14.200>>", output, "prompt did not reflect the latest rigctld frequency: " + output)
            self.assertGreater(rig_lines.count("f"), reads_before_prompt, "prompt return did not query rigctld")
            for frequency in ("1.806", "3.566", "5.3465", "5.360", "5.4035", "7.066", "7.110", "10.146", "14.066", "14.110", "18.106", "28.066"):
                self.assertIn(frequency + " MHz", output, output)
            self.assertIn("5.360 MHz - 9.15 watts ERP Maximum", output, output)
            self.assertNotIn("7.1135 MHz", output)
            rig_frequency[0] = 14500000
            reads_before_log = rig_lines.count("f")
            proc.stdin.write(b"/logqso AG7EW\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "ADIF QSO sent" not in output:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            ready, _, _ = select.select([udp_listener], [], [], 2)
            self.assertTrue(ready, "ragrc did not send /logqso UDP record")
            record, address = udp_listener.recvfrom(4096)
            self.assertEqual(address[0], "127.0.0.1")
            record = record.decode("ascii")
            self.assertGreater(rig_lines.count("f"), reads_before_log, "/logqso did not refresh rigctld frequency")
            self.assertIn("<FREQ:6>14.500", record, record)
            proc.stdin.write(b"/frequency 7.110\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and "F 7110000" not in rig_lines:
                ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                if ready:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn("F 7110000", rig_lines, "output=" + repr(output) + " rig=" + repr(rig_lines))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "f" not in rig_lines[rig_lines.index("F 7110000") + 1:]:
                time.sleep(0.05)
            self.assertIn("f", rig_lines[rig_lines.index("F 7110000") + 1:], "CLI did not verify its frequency readback: " + repr(rig_lines))
            self.assertNotIn("refused the frequency change", output)
            self.assertIn("N0CALL - 7.110>>", output, output)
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
            udp_listener.close()
            command_listener.close()
            kiss_listener.close()
            rig_listener.close()

    def test_up_down_recall_command_and_text_history(self):
        import select
        import time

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
        udp_listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_listener.bind(("127.0.0.1", 0))
        udp_listener.setblocking(False)
        logqso_port = udp_listener.getsockname()[1]
        failures = []
        connections = []
        outbound = bytearray()
        stop = threading.Event()

        def command_host():
            try:
                conn, _ = command_listener.accept()
                connections.append(conn)
                conn.settimeout(0.2)
                buffer = b""
                while not stop.is_set():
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
                while not stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return
                    for byte in chunk:
                        outbound.append(byte)
                        if byte == 0xC0:
                            if in_frame and len(buffer) >= 3:
                                command = buffer[0] & 0x0F
                                payload = bytes(buffer[1:])
                                if command == 0x0C and len(payload) >= 2:
                                    conn.sendall(bytes((0xC0, buffer[0], payload[0], payload[1], 0xC0)))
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
        master_fd, slave_fd = pty.openpty()
        proc = subprocess.Popen(
            [binary, "--host", "127.0.0.1", "--kiss-port", str(kiss_port),
             "--command-port", str(command_port), "--call", "N0CALL", "--listen",
             "--rig-port", "1", "--logqso-port", str(logqso_port)],
            stdin=slave_fd, stdout=slave_fd, stderr=subprocess.PIPE, close_fds=True,
            bufsize=0,
        )
        os.close(slave_fd)
        output = ""

        def wait_output(needle, timeout=5):
            nonlocal output
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and needle not in output:
                ready, _, _ = select.select([master_fd], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn(needle, output, f"{output}; process={proc.poll()}; stderr={proc.stderr.read().decode(errors='replace') if proc.poll() is not None and proc.stderr else ''}")

        def wait_new_output(start, needle, timeout=5):
            nonlocal output
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and needle not in output[start:]:
                ready, _, _ = select.select([master_fd], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn(needle, output[start:], output)

        try:
            wait_output("N0CALL - unknown>>")
            start = len(outbound)
            os.write(master_fd, b"/unknown-command must-not-transmit\n")
            wait_output("Unknown command: /unknown-command must-not-transmit")
            time.sleep(0.2)
            self.assertEqual(bytes(outbound[start:]), b"", "slash-prefixed input reached the modem")
            os.write(master_fd, b"/frequency presets\n")
            wait_output("Frequency presets (MHz)")
            start = len(output)
            os.write(master_fd, b"\x1b[A")
            wait_new_output(start, "N0CALL - unknown>>/frequency presets")
            start = len(output)
            os.write(master_fd, b"\x1b[B")
            wait_new_output(start, "N0CALL - unknown>>")
            start = len(output)
            os.write(master_fd, b"history-check")
            wait_new_output(start, "N0CALL - unknown>>history-check")
            start = len(output)
            os.write(master_fd, b"\x1b[A")
            wait_new_output(start, "N0CALL - unknown>>/frequency presets")
            start = len(output)
            os.write(master_fd, b"\x1b[B")
            wait_new_output(start, "N0CALL - unknown>>history-check")
            os.write(master_fd, b"\r")
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and "*** Message Sent" not in output:
                ready, _, _ = select.select([master_fd], [], [], 0.2)
                if ready:
                    chunk = os.read(master_fd, 4096)
                    if not chunk:
                        break
                    output += chunk.decode(errors="replace")
            self.assertIn("*** Message Sent", output, output)
            start = len(output)
            os.write(master_fd, b"\x1b[A")
            wait_new_output(start, "N0CALL - unknown>>history-check")
            start = len(output)
            os.write(master_fd, b"\x1b[B")
            wait_new_output(start, "N0CALL - unknown>>")
            start = len(output)
            os.write(master_fd, b"/logqso\n")
            wait_new_output(start, "Usage: /logqso <REMOTE_CALL>")
            self.assertFalse(select.select([udp_listener], [], [], 0.05)[0], "empty /logqso unexpectedly sent a datagram")
            start = len(output)
            os.write(master_fd, b"/logqso AG7EW\n")
            wait_new_output(start, "ADIF")
            ready, _, _ = select.select([udp_listener], [], [], 2)
            self.assertTrue(ready, "ragrc did not send a UDP log entry")
            packet, address = udp_listener.recvfrom(4096)
            self.assertEqual(address[0], "127.0.0.1")
            record = packet.decode("ascii")
            for field in ("<CALL:5>AG7EW", "<STATION_CALLSIGN:6>N0CALL", "<MODE:7>RAGTIME"):
                self.assertIn(field, record, record)
            self.assertRegex(record, r"<QSO_DATE:8>\d{8}")
            self.assertRegex(record, r"<TIME_ON:6>\d{6}")
            self.assertTrue(record.endswith("<EOR>\n"), repr(record))
            os.write(master_fd, b"/quit\n")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.05)
            self.assertIsNotNone(proc.poll(), "ragrc did not exit after /quit")
            self.assertEqual(proc.returncode, 0, proc.stderr.read().decode(errors="replace"))
            self.assertFalse(failures, failures)
        finally:
            stop.set()
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            if proc.stderr:
                proc.stderr.close()
            os.close(master_fd)
            for conn in connections:
                conn.close()
            udp_listener.close()
            command_listener.close()
            kiss_listener.close()

    def test_slash_prefixed_once_is_rejected_before_connection(self):
        binary = os.environ.get("RAGRC_BINARY", "ragrc")
        if not os.path.isfile(binary):
            binary = os.path.abspath(binary)
        proc = subprocess.run(
            [binary, "--call", "N0CALL", "--once", "/frequency presets"],
            text=True, capture_output=True, timeout=3,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("reserved for commands", proc.stderr)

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
