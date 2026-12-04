#include <algorithm>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <cctype>
#include <cstring>
#include <deque>
#include <iomanip>
#include <iostream>
#include <optional>
#include <poll.h>
#include <sstream>
#include <string>
#include <ctime>
#include <vector>

#include <netdb.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <termios.h>
#include <unistd.h>

#include "ragtime/broadcast/BroadcastChat.h"
#include "ragtime/link/Data2GLink.h"
#include "ragtime/link/HostLink.h"
#include "ragtime/protocol/Stream.h"
#include "ragtime/radio/Bands.h"
#include "ragtime/radio/HotFrequencies.h"

namespace
{

using ragtime::broadcast::BroadcastChat;
using ragtime::broadcast::Message;
using ragtime::link::HostLink;

struct Options
{
    std::string host = "127.0.0.1";
    int kissPort = 8100;
    int commandPort = 8300;
    std::string rigHost = "127.0.0.1";
    int rigPort = 4532;
    int logqsoPort = 2333;
    std::string call;
    std::string locator;
    std::optional<std::string> once;
    bool listenAfterOnce = false;
};

void usage(std::ostream& out)
{
    out << "Usage: ragrc --call CALL [--host HOST] [--kiss-port PORT] "
           "[--command-port PORT] [--locator GRID] [--once MESSAGE] [--listen] [--rig-host HOST] [--rig-port PORT] [--logqso-port PORT]\n"
           "Connect to data2g-host, send broadcast text, and print received chat.\n"
           "Without --once, type messages on stdin; Ctrl-D exits.\n"
           "With --listen, stay connected after --once and keep printing received chat.\n"
           "Interactive commands: /frequency <MHz|kHz|Hz>; /logqso <REMOTE_CALL> sends an ADIF QSO via UDP to localhost (default port 2333); /quit exits.\n";
}

bool portValue(const char* text, int& out)
{
    int value = 0;
    const char* end = text + std::strlen(text);
    auto parsed = std::from_chars(text, end, value);
    if (parsed.ec != std::errc() || parsed.ptr != end || value < 1 || value > 65535) return false;
    out = value;
    return true;
}

bool parse(int argc, char** argv, Options& options)
{
    for (int i = 1; i < argc; ++i)
    {
        std::string arg = argv[i];
        if (arg == "--help" || arg == "-h")
        {
            usage(std::cout);
            return false;
        }
        if (arg == "--listen")
        {
            options.listenAfterOnce = true;
            continue;
        }
        if (i + 1 >= argc)
        {
            std::cerr << "Missing value for " << arg << "\n";
            return false;
        }
        const char* value = argv[++i];
        if (arg == "--host") options.host = value;
        else if (arg == "--call") options.call = value;
        else if (arg == "--locator") options.locator = value;
        else if (arg == "--once") options.once = value;
        else if (arg == "--rig-host") options.rigHost = value;
        else if (arg == "--kiss-port")
        {
            if (!portValue(value, options.kissPort))
            {
                std::cerr << "Invalid KISS port: " << value << "\n";
                return false;
            }
        }
        else if (arg == "--command-port")
        {
            if (!portValue(value, options.commandPort))
            {
                std::cerr << "Invalid command port: " << value << "\n";
                return false;
            }
        }
        else if (arg == "--rig-port")
        {
            if (!portValue(value, options.rigPort))
            {
                std::cerr << "Invalid rigctld port: " << value << "\n";
                return false;
            }
        }
        else if (arg == "--logqso-port")
        {
            if (!portValue(value, options.logqsoPort))
            {
                std::cerr << "Invalid logqso UDP port: " << value << "\n";
                return false;
            }
        }
        else
        {
            std::cerr << "Unknown option: " << arg << "\n";
            usage(std::cerr);
            return false;
        }
    }
    if (options.call.empty())
    {
        std::cerr << "--call is required\n";
        usage(std::cerr);
        return false;
    }
    return true;
}

int connectUdpLoopback(int port)
{
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return -1;
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_port = htons(static_cast<uint16_t>(port));
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0)
    {
        close(fd);
        return -1;
    }
    return fd;
}

std::string adifField(const std::string& name, const std::string& value)
{
    return "<" + name + ":" + std::to_string(value.size()) + ">" + value + " ";
}

std::optional<std::string> makeAdifQso(const std::string& remoteCall, const std::string& ownCall, std::time_t timestamp, uint64_t frequencyHz)
{
    const std::string call = ragtime::protocol::normalCallsign(remoteCall);
    if (call.empty() || !std::all_of(call.begin(), call.end(), [](unsigned char ch) { return std::isalnum(ch) || ch == '/'; }))
        return std::nullopt;
    std::tm utc{};
    if (gmtime_r(&timestamp, &utc) == nullptr) return std::nullopt;
    std::ostringstream date;
    date << std::put_time(&utc, "%Y%m%d");
    std::ostringstream time;
    time << std::put_time(&utc, "%H%M%S");
    const std::string frequencyMHz = ragtime::radio::formatMHz(frequencyHz);
    const size_t suffix = frequencyMHz.find(" MHz");
    const std::string frequency = suffix == std::string::npos ? frequencyMHz : frequencyMHz.substr(0, suffix);
    return adifField("CALL", call) + adifField("STATION_CALLSIGN", ownCall) +
           adifField("QSO_DATE", date.str()) + adifField("TIME_ON", time.str()) +
           adifField("FREQ", frequency) + adifField("MODE", "RAGTIME") + "<EOR>\n";
}

int sendUdpLoopback(int port, const std::string& payload)
{
    const int fd = connectUdpLoopback(port);
    if (fd < 0) return -1;
    const ssize_t sent = send(fd, payload.data(), payload.size(), MSG_NOSIGNAL);
    close(fd);
    return sent == static_cast<ssize_t>(payload.size()) ? 0 : -1;
}

int connectTcp(const std::string& host, int port)
{
    addrinfo hints{};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* addresses = nullptr;
    const std::string service = std::to_string(port);
    int rc = getaddrinfo(host.c_str(), service.c_str(), &hints, &addresses);
    if (rc != 0)
    {
        std::cerr << "Cannot resolve " << host << ": " << gai_strerror(rc) << "\n";
        return -1;
    }
    int fd = -1;
    for (addrinfo* address = addresses; address != nullptr; address = address->ai_next)
    {
        fd = socket(address->ai_family, address->ai_socktype, address->ai_protocol);
        if (fd < 0) continue;
        if (connect(fd, address->ai_addr, address->ai_addrlen) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(addresses);
    if (fd < 0) std::cerr << "Cannot connect to " << host << ":" << port << ": " << std::strerror(errno) << "\n";
    return fd;
}

bool sendAll(int fd, const uint8_t* bytes, size_t length)
{
    size_t sent = 0;
    while (sent < length)
    {
        ssize_t count = send(fd, bytes + sent, length - sent, MSG_NOSIGNAL);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) return false;
        sent += static_cast<size_t>(count);
    }
    return true;
}

bool sendAll(int fd, const std::string& text)
{
    return sendAll(fd, reinterpret_cast<const uint8_t*>(text.data()), text.size());
}

bool readRigLine(int fd, std::string& line, int timeoutMs = 3000)
{
    line.clear();
    while (line.size() < 256)
    {
        pollfd ready{fd, POLLIN, 0};
        int result = poll(&ready, 1, timeoutMs);
        if (result <= 0 || !(ready.revents & POLLIN)) return false;
        char byte = 0;
        ssize_t count = recv(fd, &byte, 1, 0);
        if (count != 1) return false;
        if (byte == '\n')
        {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            return true;
        }
        line += byte;
    }
    return false;
}

bool setRigFrequency(int fd, uint64_t hz, std::string& error)
{
    std::string answer;
    bool ok = sendAll(fd, "\\chk_vfo\n") && readRigLine(fd, answer);
    const bool vfo = answer == "1" || answer == "CHKVFO 1";
    if (!ok) error = "rigctld did not answer the VFO check";
    else
    {
        const std::string command = "F " + std::string(vfo ? "currVFO " : "") + std::to_string(hz) + "\n";
        ok = sendAll(fd, command) && readRigLine(fd, answer);
        if (!ok) error = "rigctld did not answer the frequency command";
        else if (answer != "RPRT 0")
        {
            // Some rigctld backends report an error even though the rig accepted
            // the tune. Trust a matching frequency readback, not the status alone.
            const std::string readCommand = vfo ? "f currVFO\n" : "f\n";
            std::string readback;
            if (sendAll(fd, readCommand) && readRigLine(fd, readback))
            {
                const std::optional<uint64_t> actual = ragtime::radio::parseFrequency(readback + " Hz");
                if (actual && *actual == hz) return true;
            }
            error = "rigctld refused the frequency change: " + answer;
            ok = false;
        }
    }
    return ok;
}

std::optional<uint64_t> parseCommandFrequency(const std::string& text)
{
    std::optional<uint64_t> hz = ragtime::radio::parseFrequency(text);
    if (hz) return hz;
    // Also accept radio-style grouping such as 14.100.00.
    size_t first = text.find('.');
    if (first == std::string::npos) return std::nullopt;
    size_t second = text.find('.', first + 1);
    if (second == std::string::npos || text.find('.', second + 1) != std::string::npos) return std::nullopt;
    std::string grouped = text;
    grouped.erase(second, 1);
    return ragtime::radio::parseFrequency(grouped);
}

std::optional<uint64_t> frequencyPreset(const std::string& name)
{
    struct Preset
    {
        const char* name;
        uint64_t hz;
    };
    static const Preset presets[] = {
        {"1.806", 1806000},
        {"3.566", 3566000},
        {"5.3465", 5346500}, {"5.360", 5360000}, {"5.4035", 5403500},
        {"7.066", 7066000}, {"7.110", 7110000},
        {"10.146", 10146000},
        {"14.066", 14066000}, {"14.110", 14110000},
        {"18.106", 18106000},
        {"28.066", 28066000},
    };
    std::string key = name;
    const auto first = key.find_first_not_of(" \t\r\n");
    const auto last = key.find_last_not_of(" \t\r\n");
    if (first == std::string::npos) return std::nullopt;
    key = key.substr(first, last - first + 1);
    for (char& c : key) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    for (const Preset& preset : presets)
        if (key == preset.name) return preset.hz;
    return std::nullopt;
}

std::string frequencyPresetList()
{
    struct Preset
    {
        const char* name;
        uint64_t hz;
        const char* note;
    };
    static const Preset presets[] = {
        {"1.806", 1806000, ""},
        {"3.566", 3566000, ""},
        {"5.3465", 5346500, ""},
        {"5.360", 5360000, " - 9.15 watts ERP Maximum"},
        {"5.4035", 5403500, ""},
        {"7.066", 7066000, ""},
        {"7.110", 7110000, ""},
        {"10.146", 10146000, ""},
        {"14.066", 14066000, ""},
        {"14.110", 14110000, ""},
        {"18.106", 18106000, ""},
        {"28.066", 28066000, ""},
    };
    std::ostringstream out;
    out << "Frequency presets (MHz):";
    for (const Preset& preset : presets)
        out << "\n  " << preset.name << " MHz" << preset.note;
    return out.str();
}

std::string statusName(Message::State state)
{
    switch (state)
    {
        case Message::State::Queued: return "Queued";
        case Message::State::Sending: return "Sending";
        case Message::State::Held: return "Waiting for channel";
        case Message::State::Sent: return "Sent";
        case Message::State::NotSent: return "Not sent";
        case Message::State::Cancelled: return "Cancelled";
        case Message::State::Acknowledged: return "Acknowledged";
        case Message::State::Heard: return "Heard";
    }
    return "Unknown";
}

std::string clockText(uint64_t unixSeconds)
{
    const std::time_t timestamp = static_cast<std::time_t>(unixSeconds);
    std::tm localTime{};
    localtime_r(&timestamp, &localTime);
    std::ostringstream out;
    out << std::put_time(&localTime, "%H:%M");
    return out.str();
}

void printChatLine(const std::string& callsign, const std::string& text, uint64_t unixSeconds)
{
    const bool color = isatty(STDOUT_FILENO);
    if (color) std::cout << "\033[36m";
    std::cout << "[" << clockText(unixSeconds) << "]";
    if (color) std::cout << "\033[0m <\033[1;32m";
    else std::cout << " <";
    std::cout << callsign;
    if (color) std::cout << "\033[0m> ";
    else std::cout << "> ";
    std::cout << text << "\n" << std::flush;
}

void printSystem(const std::string& text)
{
    if (isatty(STDOUT_FILENO)) std::cout << "\033[1;33m";
    std::cout << "*** " << text;
    if (isatty(STDOUT_FILENO)) std::cout << "\033[0m";
    std::cout << "\n" << std::flush;
}

uint64_t nowMs()
{
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::milliseconds>(
                                     std::chrono::system_clock::now().time_since_epoch())
                                     .count());
}

std::string promptText(const std::string& callsign, uint64_t frequencyHz)
{
    std::string frequency = ragtime::radio::formatMHz(frequencyHz);
    constexpr const char* suffix = " MHz";
    if (frequency.size() >= 4 && frequency.compare(frequency.size() - 4, 4, suffix) == 0)
        frequency.erase(frequency.size() - 4);
    return callsign + " - " + frequency + ">>";
}

} // namespace

int main(int argc, char** argv)
{
    Options options;
    if (!parse(argc, argv, options)) return argc > 1 && (std::string(argv[1]) == "--help" || std::string(argv[1]) == "-h") ? 0 : 2;

    if (options.once && !options.once->empty() && options.once->front() == '/')
    {
        std::cerr << "Slash-prefixed input is reserved for commands and cannot be sent with --once; use interactive stdin.\n";
        return 2;
    }

    const std::string normalized = ragtime::protocol::normalCallsign(options.call);
    if (normalized.empty())
    {
        std::cerr << "Invalid callsign: " << options.call << "\n";
        return 2;
    }
    HostLink link({normalized, true, false});
    BroadcastChat chat(link);
    BroadcastChat::Settings settings;
    settings.callsign = normalized;
    settings.locator = options.locator;
    settings.software = "Ragtime CLI";
    chat.setSettings(settings, 0);

    int commandFd = connectTcp(options.host, options.commandPort);
    if (commandFd < 0) return 1;
    int kissFd = connectTcp(options.host, options.kissPort);
    if (kissFd < 0)
    {
        close(commandFd);
        return 1;
    }
    int rigFd = connectTcp(options.rigHost, options.rigPort);
    std::string vfoReply;
    bool rigVfo = false;
    bool frequencyKnown = false;
    uint64_t currentFrequencyHz = 0;
    if (rigFd >= 0)
    {
        if (sendAll(rigFd, "\\chk_vfo\n") && readRigLine(rigFd, vfoReply))
        {
            rigVfo = vfoReply == "1" || vfoReply == "CHKVFO 1";
            std::string frequencyReply;
            const std::string readCommand = rigVfo ? "f currVFO\n" : "f\n";
            if (sendAll(rigFd, readCommand) && readRigLine(rigFd, frequencyReply))
            {
                std::optional<uint64_t> frequency = ragtime::radio::parseFrequency(frequencyReply + " Hz");
                if (frequency)
                {
                    currentFrequencyHz = *frequency;
                    frequencyKnown = true;
                }
            }
        }
        close(rigFd);
    }
    auto refreshRigFrequency = [&]() {
        int fd = connectTcp(options.rigHost, options.rigPort);
        if (fd < 0)
        {
            frequencyKnown = false;
            return;
        }
        std::string vfoReply;
        std::string frequencyReply;
        const bool vfoChecked = sendAll(fd, "\\chk_vfo\n") && readRigLine(fd, vfoReply);
        if (vfoChecked)
        {
            rigVfo = vfoReply == "1" || vfoReply == "CHKVFO 1";
            const std::string readCommand = rigVfo ? "f currVFO\n" : "f\n";
            if (sendAll(fd, readCommand) && readRigLine(fd, frequencyReply))
            {
                const std::optional<uint64_t> frequency = ragtime::radio::parseFrequency(frequencyReply + " Hz");
                if (frequency)
                {
                    currentFrequencyHz = *frequency;
                    frequencyKnown = true;
                    close(fd);
                    return;
                }
            }
        }
        frequencyKnown = false;
        close(fd);
    };
    auto renderPrompt = [&]() {
        refreshRigFrequency();
        std::string prompt = frequencyKnown ? promptText(normalized, currentFrequencyHz) : normalized + " - unknown>>";
        std::cout << "\r" << prompt << std::flush;
    };
    auto renderEditedLine = [&](const std::string& current) {
        std::string prompt = frequencyKnown ? promptText(normalized, currentFrequencyHz) : normalized + " - unknown>>";
        std::cout << "\r\033[K" << prompt << current << std::flush;
    };
    auto setFrequency = [&](uint64_t hz, std::string& error) {
        int fd = connectTcp(options.rigHost, options.rigPort);
        if (fd < 0)
        {
            error = "Cannot connect to rigctld at " + options.rigHost + ":" + std::to_string(options.rigPort);
            return false;
        }
        const bool ok = setRigFrequency(fd, hz, error);
        if (ok)
        {
            close(fd);
            currentFrequencyHz = hz;
            frequencyKnown = true;
            return true;
        }
        int readFd = connectTcp(options.rigHost, options.rigPort);
        std::string readback;
        const std::string readCommand = rigVfo ? "f currVFO\n" : "f\n";
        const bool read = readFd >= 0 && sendAll(readFd, readCommand) && readRigLine(readFd, readback);
        if (readFd >= 0) close(readFd);
        if (read)
        {
            const std::optional<uint64_t> actual = ragtime::radio::parseFrequency(readback + " Hz");
            if (actual && *actual == hz)
            {
                currentFrequencyHz = hz;
                frequencyKnown = true;
                error.clear();
                return true;
            }
        }
        return false;
    };

    const uint64_t started = nowMs();
    link.commandUp(started);
    bool groupOpen = false;
    const bool interactiveOnce = options.listenAfterOnce && options.once.has_value();
    bool submitted = false;
    bool initialOnceQueued = false;
    bool onceFinished = false;
    uint64_t onceId = 0;
    bool failed = false;
    bool promptVisible = false;
    std::string inputBuffer;
    std::deque<std::string> inputLines;
    std::vector<std::string> inputHistory;
    size_t historyPosition = 0;
    std::string historyDraft;
    bool historyBrowsing = false;
    std::string escapeSequence;
    bool stdinOpen = !options.once.has_value() || interactiveOnce;
    const bool interactiveTerminal = stdinOpen && isatty(STDIN_FILENO);
    termios savedTerminal{};
    bool terminalConfigured = false;
    if (interactiveTerminal && tcgetattr(STDIN_FILENO, &savedTerminal) == 0)
    {
        termios raw = savedTerminal;
        raw.c_lflag &= static_cast<tcflag_t>(~(ICANON | ECHO));
        raw.c_iflag &= static_cast<tcflag_t>(~(ICRNL | IXON));
        raw.c_cc[VMIN] = 1;
        raw.c_cc[VTIME] = 0;
        terminalConfigured = tcsetattr(STDIN_FILENO, TCSANOW, &raw) == 0;
    }
    struct TerminalRestore
    {
        termios* saved;
        bool* configured;
        ~TerminalRestore()
        {
            if (*configured) tcsetattr(STDIN_FILENO, TCSANOW, saved);
        }
    } terminalRestore{&savedTerminal, &terminalConfigured};

    if (!options.once) std::cerr << "Connecting to " << options.host << "; waiting for D2G group...\n";
    while (!onceFinished)
    {
        const uint64_t now = nowMs();
        link.tick(now);
        chat.tick(now);

        std::string commandOut = link.takeCommandOutput();
        if (!commandOut.empty() && !sendAll(commandFd, commandOut))
        {
            std::cerr << "data2g-host command connection closed while writing\n";
            failed = true;
            break;
        }
        if (stdinOpen && groupOpen && !submitted && !promptVisible && inputLines.empty())
        {
            renderPrompt();
            promptVisible = true;
        }
        std::vector<uint8_t> kissOut = link.takeKissOutput();
        if (!kissOut.empty() && !sendAll(kissFd, kissOut.data(), kissOut.size()))
        {
            std::cerr << "data2g-host KISS connection closed while writing\n";
            failed = true;
            break;
        }

        for (const HostLink::Event& event : link.takeEvents())
        {
            if (event.type == HostLink::Event::Type::GroupOpen)
            {
                groupOpen = true;
                printSystem("Connected; D2G group open on KISS port " + std::to_string(event.number));
                promptVisible = false;
            }
            for (const ragtime::protocol::Record& record : chat.onEvent(event, now))
            {
                const auto* text = record.as<ragtime::protocol::Text>();
                if (text != nullptr)
                {
                    if (promptVisible) std::cout << "\r\033[K" << std::flush;
                    printChatLine(record.header.callsign,
                                  text->to.empty() ? text->text : "-> " + text->to + ": " + text->text,
                                  record.header.time);
                    promptVisible = false;
                }
            }
            const Message* message = onceId != 0 ? chat.find(onceId) : nullptr;
            if (message != nullptr && (message->state == Message::State::Sent || message->state == Message::State::NotSent))
            {
                printSystem(message->state == Message::State::Sent ? "Sending Message" : "Message " + statusName(message->state));
                if (message->state == Message::State::NotSent) failed = true;
                onceFinished = options.once.has_value() && !options.listenAfterOnce;
            }
        }

        if (stdinOpen && groupOpen && !submitted && !promptVisible && inputLines.empty())
        {
            renderPrompt();
            promptVisible = true;
        }
        if (groupOpen && !submitted)
        {
            std::string text;
            if (options.once && !initialOnceQueued)
            {
                text = *options.once;
                initialOnceQueued = true;
                submitted = true;
            }
            else if (!inputLines.empty())
            {
                text = std::move(inputLines.front());
                inputLines.pop_front();
                submitted = true;
            }
            if (submitted)
            {
                std::vector<uint64_t> ids = chat.send(text, {}, now);
                if (ids.empty())
                {
                    std::cerr << "Message was empty, too long, or could not be encoded\n";
                    if (options.once) failed = true;
                    submitted = false;
                }
                else
                {
                    onceId = ids.back();
                    for (uint64_t id : ids)
                    {
                        const Message* queued = chat.find(id);
                        if (queued != nullptr) printChatLine(normalized, queued->text, now / 1000);
                    }
                }
            }
        }

        if (onceId != 0)
        {
            const Message* message = chat.find(onceId);
            if (message != nullptr && (message->state == Message::State::Sent || message->state == Message::State::NotSent))
            {
                printSystem("Message " + statusName(message->state));
                if (message->state == Message::State::NotSent) failed = true;
                if (options.once && !options.listenAfterOnce)
                    onceFinished = true;
                else
                {
                    onceId = 0;
                    submitted = false;
                }
            }
        }

        pollfd fds[3] = {{commandFd, POLLIN, 0}, {kissFd, POLLIN, 0}, {STDIN_FILENO, static_cast<short>(stdinOpen && groupOpen && !submitted ? POLLIN : 0), 0}};
        int ready = poll(fds, 3, 100);
        if (ready < 0 && errno != EINTR)
        {
            std::cerr << "poll failed: " << std::strerror(errno) << "\n";
            failed = true;
            break;
        }
        if (fds[0].revents & (POLLERR | POLLHUP | POLLNVAL))
        {
            std::cerr << "data2g-host command connection lost\n";
            failed = true;
            break;
        }
        if (fds[1].revents & (POLLERR | POLLHUP | POLLNVAL))
        {
            std::cerr << "data2g-host KISS connection lost\n";
            failed = true;
            break;
        }
        if (fds[0].revents & POLLIN)
        {
            char bytes[4096];
            ssize_t count = recv(commandFd, bytes, sizeof bytes, 0);
            if (count <= 0)
            {
                std::cerr << "data2g-host command connection closed\n";
                failed = true;
                break;
            }
            link.commandBytes(bytes, static_cast<size_t>(count), nowMs());
        }
        if (fds[1].revents & POLLIN)
        {
            uint8_t bytes[4096];
            ssize_t count = recv(kissFd, bytes, sizeof bytes, 0);
            if (count <= 0)
            {
                std::cerr << "data2g-host KISS connection closed\n";
                failed = true;
                break;
            }
            link.kissBytes(bytes, static_cast<size_t>(count), nowMs());
        }
        if (fds[2].revents & (POLLERR | POLLHUP | POLLNVAL))
        {
            stdinOpen = false;
            if (!onceId) onceFinished = true;
        }
        if (fds[2].revents & POLLIN)
        {
            char bytes[1024];
            ssize_t count = read(STDIN_FILENO, bytes, sizeof bytes);
            if (count <= 0)
            {
                stdinOpen = false;
                if (!onceId) onceFinished = true;
            }
            else
            {
                if (interactiveTerminal && terminalConfigured)
                {
                    for (ssize_t i = 0; i < count; ++i)
                    {
                        const unsigned char ch = static_cast<unsigned char>(bytes[i]);
                        if (!escapeSequence.empty() || ch == 0x1b)
                        {
                            escapeSequence.push_back(static_cast<char>(ch));
                            if (escapeSequence == "\x1b[A" || escapeSequence == "\x1b[B")
                            {
                                const size_t lastNewline = inputBuffer.find_last_of('\n');
                                const size_t lineStart = lastNewline == std::string::npos ? 0 : lastNewline + 1;
                                std::string& current = inputBuffer;
                                const std::string currentLine = current.substr(lineStart);
                                if (escapeSequence == "\x1b[A" && !inputHistory.empty() && historyPosition > 0)
                                {
                                    if (!historyBrowsing)
                                    {
                                        historyDraft = currentLine;
                                        historyBrowsing = true;
                                    }
                                    --historyPosition;
                                    const std::string recalled = inputHistory[historyPosition];
                                    current.replace(lineStart, std::string::npos, recalled);
                                    renderEditedLine(recalled);
                                }
                                else if (escapeSequence == "\x1b[B" && historyBrowsing)
                                {
                                    if (historyPosition + 1 < inputHistory.size())
                                    {
                                        ++historyPosition;
                                        const std::string recalled = inputHistory[historyPosition];
                                        current.replace(lineStart, std::string::npos, recalled);
                                    }
                                    else
                                    {
                                        historyPosition = inputHistory.size();
                                        current.replace(lineStart, std::string::npos, historyDraft);
                                        historyBrowsing = false;
                                    }
                                    renderEditedLine(current.substr(lineStart));
                                }
                                escapeSequence.clear();
                            }
                            else if (escapeSequence.size() >= 3 || (escapeSequence.size() == 1 && ch != 0x1b))
                                escapeSequence.clear();
                            continue;
                        }
                        if (ch == 0x7f || ch == 0x08)
                        {
                            const size_t lastNewline = inputBuffer.find_last_of('\n');
                            if (!inputBuffer.empty() && (lastNewline == std::string::npos || lastNewline + 1 < inputBuffer.size()))
                            {
                                inputBuffer.pop_back();
                                historyBrowsing = false;
                                renderEditedLine(inputBuffer.substr(lastNewline == std::string::npos ? 0 : lastNewline + 1));
                            }
                            continue;
                        }
                        if (ch == '\r' || ch == '\n')
                        {
                            inputBuffer.push_back('\n');
                            std::cout << "\r\n" << std::flush;
                            promptVisible = false;
                            historyBrowsing = false;
                            continue;
                        }
                        if (ch >= 0x20 && ch != 0x7f)
                        {
                            inputBuffer.push_back(static_cast<char>(ch));
                            historyBrowsing = false;
                            renderEditedLine(inputBuffer.substr(inputBuffer.find_last_of('\n') == std::string::npos ? 0 : inputBuffer.find_last_of('\n') + 1));
                        }
                    }
                }
                else
                {
                    inputBuffer.append(bytes, static_cast<size_t>(count));
                }
                size_t newline = inputBuffer.find('\n');
                while (newline != std::string::npos)
                {
                    std::string line = inputBuffer.substr(0, newline);
                    if (!line.empty() && line.back() == '\r') line.pop_back();
                    const std::string historyEntry = line;
                    if (line == "/quit")
                    {
                        inputLines.clear();
                        stdinOpen = false;
                        onceFinished = true;
                    }
                    else if (line.rfind("/logqso", 0) == 0 &&
                        (line.size() == 7 || line[7] == ' ' || line[7] == '\t'))
                    {
                        std::string remoteCall = line.substr(7);
                        const size_t first = remoteCall.find_first_not_of(" \t");
                        if (first == std::string::npos)
                            printSystem("Usage: /logqso <REMOTE_CALL>");
                        else
                        {
                            remoteCall.erase(0, first);
                            if (remoteCall.find_first_of(" \t") != std::string::npos)
                                printSystem("Usage: /logqso <REMOTE_CALL>");
                            else
                            {
                                refreshRigFrequency();
                                const auto record = makeAdifQso(remoteCall, normalized, std::time(nullptr), currentFrequencyHz);
                                if (!record)
                                    printSystem("Invalid remote callsign for /logqso");
                                else if (sendUdpLoopback(options.logqsoPort, *record) == 0)
                                    printSystem("ADIF QSO sent via UDP to 127.0.0.1:" + std::to_string(options.logqsoPort));
                                else
                                    printSystem("Could not send ADIF QSO via UDP to 127.0.0.1:" + std::to_string(options.logqsoPort));
                            }
                        }
                        inputLines.clear();
                    }
                    else if (line.rfind("/frequency", 0) == 0 &&
                        (line.size() == 10 || line[10] == ' ' || line[10] == '\t'))
                    {
                        const std::string argument = line.substr(10);
                        std::optional<uint64_t> hz;
                        if (argument.empty() || argument == " presets" || argument == " list")
                        {
                            printSystem(frequencyPresetList());
                        }
                        else
                        {
                            hz = frequencyPreset(argument);
                            if (!hz) hz = parseCommandFrequency(argument);
                            if (!hz)
                                printSystem("Usage: /frequency <MHz|kHz|Hz|preset>; use /frequency presets to list Ragtime presets");
                            else if (link.ptt())
                                printSystem("Cannot tune while transmitting; try again after the burst");
                            else
                            {
                                std::string error;
                                if (setFrequency(*hz, error))
                                    printSystem("Frequency set to " + ragtime::radio::formatMHz(*hz));
                                else
                                    printSystem(error);
                            }
                        }
                        inputLines.clear();
                    }
                    else if (!line.empty() && line.front() == '/')
                        printSystem("Unknown command: " + line);
                    else if (!line.empty()) inputLines.push_back(std::move(line));
                    if (!historyEntry.empty() && (inputHistory.empty() || inputHistory.back() != historyEntry))
                        inputHistory.push_back(historyEntry);
                    if (inputHistory.size() > 200) inputHistory.erase(inputHistory.begin());
                    historyPosition = inputHistory.size();
                    historyBrowsing = false;
                    historyDraft.clear();
                    inputBuffer.erase(0, newline + 1);
                    newline = inputBuffer.find('\n');
                    promptVisible = false;
                    if (stdinOpen && groupOpen && !submitted && inputLines.empty())
                    {
                        renderPrompt();
                        promptVisible = true;
                    }
                }
            }
        }
    }

    link.commandDown(nowMs());
    close(commandFd);
    close(kissFd);
    return failed ? 1 : 0;
}
