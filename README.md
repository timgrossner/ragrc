# Ragrc

Ragrc is a small terminal client for Data2G broadcast text chat. It connects to a running `data2g-host` using its command and KISS TCP ports, sends broadcast messages, and prints received chat in a compact IRC-inspired format. It reuses the Ragtime project's existing protocol and transport logic rather than reimplementing the wire format.

## Build

Requirements: CMake 3.16+, a C++17 compiler, Git, and Python 3 (for the loopback tests). CMake fetches the pinned Ragtime source revision to build the shared protocol/core library.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --target ragrc -j
ctest --test-dir build --output-on-failure
```

Install to a user-local prefix:

```sh
cmake --install build --prefix "$HOME/.local"
```

## Run

Interactive chat:

```sh
ragrc --call N0CALL --host 127.0.0.1
```

Send once, then keep listening for replies:

```sh
ragrc --call N0CALL --once "CQ CQ de N0CALL" --listen
```

Options: `--host`, `--kiss-port` (default 8100), `--command-port` (default 8300), `--call` (required), `--locator`, `--once`, and `--listen`. The Data2G host must already be running. `--rig-host` and `--rig-port` select the `rigctld` connection for tuning (defaults `127.0.0.1:4532`). In interactive mode, `/frequency 14.100` tunes to 14.100 MHz; `kHz` and `Hz` suffixes are also accepted, as is grouped radio-display notation such as `/frequency 14.100.00` (14.10000 MHz). `/frequency presets` lists standard Ragtime dial presets; `/frequency 40m-2` tunes to the named preset (names are case-insensitive). `/logqso <REMOTE_CALL>` sends one ADIF QSO record via UDP to `127.0.0.1:2333`; it includes `CALL`, `STATION_CALLSIGN`, UTC `QSO_DATE`/`TIME_ON`, and `MODE` set to `RAGTIME`. Use `--logqso-port` to override the UDP port. The preset dial frequencies follow the ranges and channels in [Ragtime Frequencies](https://github.com/baitisj/ragtime#frequencies), and may differ by region; listen first and follow your local band plan. Tuning is refused while the host reports PTT keyed. This client supports broadcast text, frequency tuning, and explicit ADIF logging with `/logqso`; it does not include file transfer, sessions, audio controls, or automatic reconnect.

## Interactive slash commands

Commands are entered at the interactive prompt and handled locally. They are not sent as broadcast messages. Type `/` and press Tab to list commands; pressing Tab after a partial command completes it when the match is unambiguous. Unknown slash-prefixed input is rejected rather than broadcast. Use Up/Down to browse the terminal history.

| Command | Description | Example |
| --- | --- | --- |
| `/commands` | List available slash commands. `/help` is an alias. | `/help` |
| `/quit` | Disconnect and exit the interactive client. `Ctrl-D` also exits. | `/quit` |
| `/frequency` | List supported Ragtime dial-frequency presets. | `/frequency presets` |
| `/frequency <frequency>` | Tune via `rigctld`. Accepts MHz, kHz, or Hz values; radio-display grouping such as `14.100.00` is also accepted. Tuning is refused while the host reports PTT keyed. | `/frequency 14.100` |
| `/frequency <preset>` | Tune to a named preset. Preset names are case-insensitive; see `/frequency presets` for the list. Frequencies are US dial presets and may vary by region—listen first and follow your local band plan. | `/frequency 40m-2` |
| `/logqso <REMOTE_CALL>` | Send one ADIF QSO record via UDP, including remote and station callsigns, UTC date/time, and mode `RAGTIME`. Default destination is `127.0.0.1:2333`; configure the UDP port with `--logqso-port`. | `/logqso W1ABC` |

Frequency tuning connects to `rigctld` at `127.0.0.1:4532` by default; override this with `--rig-host` and `--rig-port`. QSO logging sends to UDP localhost; it does not persist the record itself. These slash commands require an interactive session after the Data2G broadcast group opens.

## Upstream core, credits, and references

Ragrc uses the `ragtime_core` library and Data2G protocol/transport code from [Ragtime](https://github.com/baitisj/ragtime), maintained by [Jeff Baitis (AG7EW, @baitisj)](https://github.com/baitisj). CMake fetches a pinned Ragtime revision (`8e33a5c45f497cf97f72bac3278e88fc91e3c6af`) so builds use a reproducible upstream source version; see the [pinned core source](https://github.com/baitisj/ragtime/tree/8e33a5c45f497cf97f72bac3278e88fc91e3c6af/core) and [dependency declaration](CMakeLists.txt).

Ragtime is distributed under the [MIT License](https://github.com/baitisj/ragtime/blob/main/LICENSE); the upstream license is included in this repository as `LICENSE`. Ragrc is a separate terminal client; this attribution credits the upstream library and protocol implementation, not authorship of Ragrc. For the modem and host that Ragtime and Ragrc communicate with, see [Data2G by Andrew Rodland (KC2G)](https://github.com/arodland/Data2G).
