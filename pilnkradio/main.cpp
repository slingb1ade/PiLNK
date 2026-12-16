// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * pilnkradio - standalone PiLNK radio daemon (v2 engine).
 *   librtlsdr direct + AM demod + HTTP/WebSocket control API on one port.
 *   Serves the exact same :5656 wire contract as the pilnk_bridge SDR++
 *   module it replaces, so the SDR Audio tab is unchanged.
 *
 * Copyright (C) 2026 AJ McLachlan / PiLNK
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version. (Links librtlsdr and FFTW, both
 * GPL; the daemon is GPL-3.0-or-later.)
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details.
 *
 * Server code (HTTP/WS, broadcast, hardening) ported verbatim from
 * pilnk_bridge/src/main.cpp @ 5aefe59 — audit fixes H2/M1/M2 carried over.
 */
#include "json.hpp"
#include "dsp.hpp"       // v2.3.0: shared DSP (engine + bench replay)
#include <rtl-sdr.h>
#include <fftw3.h>

#include <cmath>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cerrno>
#include <csignal>
#include <cstdarg>
#include <ctime>

#include <thread>
#include <mutex>
#include <atomic>
#include <chrono>
#include <deque>
#include <vector>
#include <set>
#include <string>
#include <fstream>
#include <algorithm>
#include <condition_variable>

#include <sys/socket.h>
#include <sys/uio.h>
#include <sys/time.h>
#include <sys/stat.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <unistd.h>
#include <dlfcn.h>        // v2.1.0: optional DeepFilterNet (loaded at runtime, never linked)
#include <sys/wait.h>
#include <fcntl.h>        // v2.1.5: fsync the config and its directory
#include <memory>

using nlohmann::json;

#define PILNKRADIO_VERSION "2.3.3"
#define PILNK_FFT_SIZE     1024
#define PILNK_FFT_RATE     25.0

// ======================= logging =======================
// stdout, one line per event; systemd journal adds persistence.
__attribute__((format(printf, 2, 3)))   // #530: -Wall checks every log format
static void logLine(const char* lvl, const char* fmt, ...) {
    char msg[1024];
    va_list ap; va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);
    char ts[32];
    time_t t = time(nullptr);
    struct tm tmv; localtime_r(&t, &tmv);
    strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &tmv);
    fprintf(stdout, "[%s] [%s] %s\n", ts, lvl, msg);
    fflush(stdout);
}
#define logI(...) logLine("INF", __VA_ARGS__)
#define logW(...) logLine("WRN", __VA_ARGS__)
#define logE(...) logLine("ERR", __VA_ARGS__)

// ======================= small crypto helpers (WS handshake) =======================
// (ported verbatim from pilnk_bridge)
namespace pilnk {
    static const char* B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    static std::string base64(const uint8_t* d, size_t n) {
        // #530: unsigned accumulator. As an int, v << 8 overflowed (UB) on every
        // handshake; only the low bits are ever read, so wrapping is exactly right.
        std::string o; uint32_t v = 0; int b = -6;
        for (size_t i = 0; i < n; i++) {
            v = (v << 8) + d[i]; b += 8;
            while (b >= 0) { o.push_back(B64[(v >> b) & 0x3F]); b -= 6; }
        }
        if (b > -6) o.push_back(B64[((v << 8) >> (b + 8)) & 0x3F]);
        while (o.size() % 4) o.push_back('=');
        return o;
    }
    // minimal SHA-1
    static void sha1(const uint8_t* msg, size_t len, uint8_t out[20]) {
        uint32_t h0=0x67452301,h1=0xEFCDAB89,h2=0x98BADCFE,h3=0x10325476,h4=0xC3D2E1F0;
        size_t ml = len * 8;
        std::vector<uint8_t> m(msg, msg + len);
        m.push_back(0x80);
        while (m.size() % 64 != 56) m.push_back(0);
        for (int i = 7; i >= 0; i--) m.push_back((ml >> (i * 8)) & 0xFF);
        auto rol = [](uint32_t x, int c){ return (x << c) | (x >> (32 - c)); };
        for (size_t off = 0; off < m.size(); off += 64) {
            uint32_t w[80];
            for (int i = 0; i < 16; i++)
                w[i] = (m[off+i*4]<<24)|(m[off+i*4+1]<<16)|(m[off+i*4+2]<<8)|m[off+i*4+3];
            for (int i = 16; i < 80; i++) w[i] = rol(w[i-3]^w[i-8]^w[i-14]^w[i-16], 1);
            uint32_t a=h0,b=h1,c=h2,d=h3,e=h4;
            for (int i = 0; i < 80; i++) {
                uint32_t f,k;
                if (i<20){f=(b&c)|((~b)&d);k=0x5A827999;}
                else if (i<40){f=b^c^d;k=0x6ED9EBA1;}
                else if (i<60){f=(b&c)|(b&d)|(c&d);k=0x8F1BBCDC;}
                else {f=b^c^d;k=0xCA62C1D6;}
                uint32_t t = rol(a,5)+f+e+k+w[i];
                e=d; d=c; c=rol(b,30); b=a; a=t;
            }
            h0+=a; h1+=b; h2+=c; h3+=d; h4+=e;
        }
        uint32_t hh[5]={h0,h1,h2,h3,h4};
        for (int i = 0; i < 5; i++) { out[i*4]=hh[i]>>24; out[i*4+1]=hh[i]>>16; out[i*4+2]=hh[i]>>8; out[i*4+3]=hh[i]; }
    }
    static std::string wsAccept(const std::string& key) {
        std::string s = key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
        uint8_t dig[20]; sha1((const uint8_t*)s.data(), s.size(), dig);
        return base64(dig, 20);
    }
}

// ======================= mode mapping =======================
// Same strings as the bridge API. v2.0 implements AM only (all the fleet
// needs for airband); other known modes are recognized but rejected with 400
// at the route layer so the error is "unsupported", not "bad request".
enum PilnkMode { PILNK_MODE_AM = 0 };
static int modeFromString(const std::string& m) {
    if (m == "AM") return PILNK_MODE_AM;
    return -1;
}
static bool modeKnownButUnsupported(const std::string& m) {
    return m=="NFM"||m=="FM"||m=="WFM"||m=="DSB"||m=="USB"||m=="CW"||m=="LSB"||m=="RAW";
}
static const char* modeToString(int m) {
    switch (m) { case PILNK_MODE_AM: return "AM"; default: return ""; }
}

// ======================= limits (v2.1.5) =======================
// Shared by the control API and the config loader. Frequency: the R820T/R828D tuner range
// (24-1766 MHz). Bandwidth: the channel filter clamps its cutoff to 1.5-20 kHz, so 1-50 kHz
// covers every useful setting. Squelch: dBFS, 0 at most. Gain: an index into the tuner's steps.
static constexpr double VFO_MIN_HZ = 24e6, VFO_MAX_HZ = 1766e6;
static constexpr double BW_MIN_HZ = 1000.0, BW_MAX_HZ = 50000.0;
static constexpr double SQ_MIN_DB = -100.0, SQ_MAX_DB = 0.0;
// v2.2.0 auto squelch (spec 4): the margin, in dB, above the learned noise floor.
static constexpr double SQ_MARGIN_MIN = 3.0, SQ_MARGIN_MAX = 20.0, SQ_MARGIN_DEF = 6.0;
// v2.2.0 floor tracker (spec 3.2): one reading per 100 ms of channel audio, 30 s window,
// valid from 5 s, floor = 15th percentile.
static constexpr size_t SQ_READ_SAMPLES = 4800;
static constexpr size_t SQ_WIN = 300;
static constexpr size_t SQ_MIN_READINGS = 50;
static constexpr double SQ_PCT = 0.15;
// v2.2.0 auto gate (spec 3.3): close 3 dB under the opening level, hold 0.5 s after the signal
// drops under that, and feed the floor again once the gate has been open 60 s without a break.
static constexpr float SQ_HYST_DB = 3.0f;
static constexpr long long SQ_HANG_SAMPLES = 24000;
static constexpr unsigned long long SQ_STUCK_SAMPLES = 2880000;
// The auto gate's opening level: floor + margin once the floor is valid, the fixed level during
// warm-up, clamped to the squelch range. Shared by the DSP and the status, so they always agree.
static float autoOpenDb(bool floorValid, float floorDb, float margin, float level) {
    return std::clamp(floorValid ? floorDb + margin : level, (float)SQ_MIN_DB, (float)SQ_MAX_DB);
}

// ======================= config =======================
// Explicit read/modify/write — no autosave-on-shutdown (that pattern gave us
// the sdrpp squelch-zombie). Saved atomically (tmp + rename) on every
// state-changing command, so `playing` (operator consent) survives restarts.
struct Config {
    std::string path;

    std::string serial   = "00000002";
    int         ppm      = -7;
    double      vfoHz    = 124300000.0;
    std::string mode     = "AM";
    double      bandwidthHz = 8000.0;
    int         gainIndex   = 21;
    bool        agc      = false;
    bool        squelchEnabled = false;
    double      squelchLevel   = -50.0;
    bool        squelchAuto    = false;                 // v2.2.0: opt-in automatic squelch
    double      squelchMarginDb = SQ_MARGIN_DEF;
    std::string demod    = "clean";                     // v2.3.0: "classic" | "clean"; v2.3.2: Clean by default
    bool        demodSet = false;                       // v2.3.2: the demod in the file is a real choice
    bool        demodMigrated = false;                  // v2.3.2: load() moved an old default; main() saves once
    std::string cleanOptions = "detector=auto,hpf=200,lpf=3000";   // v2.3.0: canonical CleanOptions; v2.3.2: the bench pick
    std::string rawDemod = "classic";                   // v2.3.1: /sdr/audio_raw carries "classic" | "follow" (= demod)
    bool        playing  = false;      // consent: off by default, persisted
    int         port     = 5656;
    std::vector<std::string> allowedOrigins; // M3 enforcement lands in milestone 5
    std::string token;                       // "

    bool load(const std::string& p) {
        path = p;
        std::ifstream f(p);
        if (!f.good()) return false;
        json j;
        try { j = json::parse(f); } catch (...) {
            logE("config: %s is not valid JSON — refusing to start (fix or delete it)", p.c_str());
            exit(1);
        }
        // v2.1.5 (review of the audit fix): a value of the wrong type used to throw out of
        // j.value() and abort the engine on every start - a crash loop from one hand edit. Each
        // field is now read on its own; a wrong type or an out-of-range value falls back to the
        // default with a warning, so a bad config degrades to a working radio, never to a dead one.
        if (!j.is_object()) {
            logE("config: %s is not a JSON object — refusing to start (fix or delete it)", p.c_str());
            exit(1);
        }
        pick(j, "serial", serial); pick(j, "ppm", ppm); pick(j, "vfoHz", vfoHz); pick(j, "mode", mode);
        pick(j, "bandwidthHz", bandwidthHz); pick(j, "gainIndex", gainIndex); pick(j, "agc", agc);
        pick(j, "squelchEnabled", squelchEnabled); pick(j, "squelchLevel", squelchLevel);
        pick(j, "squelchAuto", squelchAuto); pick(j, "squelchMarginDb", squelchMarginDb);
        pick(j, "playing", playing); pick(j, "port", port); pick(j, "token", token);
        pick(j, "allowedOrigins", allowedOrigins);
        pick(j, "demod", demod); pick(j, "cleanOptions", cleanOptions); pick(j, "rawDemod", rawDemod);
        pick(j, "demodSet", demodSet);
        const Config d;   // the defaults
        if (demod != "classic" && demod != "clean") {
            logW("config: demod '%s' is not classic or clean — using %s", demod.c_str(), d.demod.c_str()); demod = d.demod; }
        // v2.3.2: a file with no demodSet key was written by an engine before 2.3.2, whose "classic" was
        // the built-in default (the dashboard offered no choice). Move it to Clean once and mark the
        // file, so it never moves again; an owner's later pick (POST /sdr/demod) is marked too and sticks.
        if (!j.contains("demodSet")) {
            if (demod == "classic") {
                logI("config: demod was the old default (classic) — now clean (the new default)");
                demod = "clean";
            }
            demodSet = true;
            demodMigrated = true;
        }
        if (rawDemod != "classic" && rawDemod != "follow") {
            logW("config: rawDemod '%s' is not classic or follow — using classic", rawDemod.c_str()); rawDemod = d.rawDemod; }
        {
            pdsp::CleanOptions o; std::string err;
            if (pdsp::CleanOptions::parse(cleanOptions, o, err)) cleanOptions = o.str();
            else { logW("config: cleanOptions '%s' refused (%s) — using %s", cleanOptions.c_str(), err.c_str(),
                        d.cleanOptions.c_str()); cleanOptions = d.cleanOptions; }
        }
        // v2.3.2: the old built-in Clean filters move with the old demod default, once (same marker).
        // Anything else an owner set is kept.
        if (demodMigrated && cleanOptions == "detector=auto,hpf=250,lpf=3400") {
            logI("config: cleanOptions were the old default — now %s (the new default)", d.cleanOptions.c_str());
            cleanOptions = d.cleanOptions;
        }
        if (!(std::isfinite(vfoHz) && vfoHz >= VFO_MIN_HZ && vfoHz <= VFO_MAX_HZ)) {
            logW("config: vfoHz %g out of range — using %.0f", vfoHz, d.vfoHz); vfoHz = d.vfoHz; }
        if (!(std::isfinite(bandwidthHz) && bandwidthHz >= BW_MIN_HZ && bandwidthHz <= BW_MAX_HZ)) {
            logW("config: bandwidthHz %g out of range — using %.0f", bandwidthHz, d.bandwidthHz); bandwidthHz = d.bandwidthHz; }
        if (!(std::isfinite(squelchLevel) && squelchLevel >= SQ_MIN_DB && squelchLevel <= SQ_MAX_DB)) {
            logW("config: squelchLevel %g out of range — using %.0f", squelchLevel, d.squelchLevel); squelchLevel = d.squelchLevel; }
        if (!(std::isfinite(squelchMarginDb) && squelchMarginDb >= SQ_MARGIN_MIN && squelchMarginDb <= SQ_MARGIN_MAX)) {
            logW("config: squelchMarginDb %g out of range — using %.0f", squelchMarginDb, d.squelchMarginDb); squelchMarginDb = d.squelchMarginDb; }
        if (gainIndex < 0 || gainIndex > 63) {
            logW("config: gainIndex %d out of range — using %d", gainIndex, d.gainIndex); gainIndex = d.gainIndex; }
        if (ppm < -500 || ppm > 500) { logW("config: ppm %d out of range — using 0", ppm); ppm = 0; }
        if (port < 1 || port > 65535) { logW("config: port %d out of range — using %d", port, d.port); port = d.port; }
        return true;
    }

    // one field: keep the default (and say so) when the stored value is the wrong type
    template <class T> static void pick(const json& j, const char* k, T& out) {
        if (!j.contains(k)) return;
        try { out = j.at(k).get<T>(); }
        catch (const std::exception&) { logW("config: %s has the wrong type — keeping the default", k); }
    }

    // v2.1.5 (STT audit item 5): the old save never checked the write. On a full disk the
    // .tmp came out short or empty, rename() put it over the good config anyway, and the next
    // start refused the broken JSON - a crash loop that only a human could end. Now: write,
    // flush, fsync and check every step; only a complete .tmp is renamed into place; then fsync
    // the directory so the rename itself survives a power cut. A failed save leaves the old
    // file exactly as it was and says so in the journal.
    bool save() {
        json j;
        j["serial"] = serial; j["ppm"] = ppm; j["vfoHz"] = vfoHz;
        j["mode"] = mode; j["bandwidthHz"] = bandwidthHz;
        j["gainIndex"] = gainIndex; j["agc"] = agc;
        j["squelchEnabled"] = squelchEnabled; j["squelchLevel"] = squelchLevel;
        j["squelchAuto"] = squelchAuto; j["squelchMarginDb"] = squelchMarginDb;
        j["playing"] = playing; j["port"] = port;
        j["allowedOrigins"] = allowedOrigins; j["token"] = token;
        j["demod"] = demod; j["cleanOptions"] = cleanOptions; j["rawDemod"] = rawDemod;
        j["demodSet"] = demodSet;
        const std::string text = j.dump(4) + "\n", tmp = path + ".tmp";
        int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
        if (fd < 0) { logE("config: save failed, cannot open %s: %s", tmp.c_str(), strerror(errno)); return false; }
        size_t off = 0;
        while (off < text.size()) {
            ssize_t n = ::write(fd, text.data() + off, text.size() - off);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) {
                logE("config: save failed writing %s: %s - %s left as it was", tmp.c_str(), n < 0 ? strerror(errno) : "short write", path.c_str());
                ::close(fd); ::unlink(tmp.c_str()); return false;
            }
            off += (size_t)n;
        }
        const int syncErr = ::fsync(fd) != 0 ? errno : 0;     // both always run: no fd leak when fsync fails
        const int closeErr = ::close(fd) != 0 ? errno : 0;
        if (syncErr || closeErr) {
            logE("config: save failed syncing %s: %s - %s left as it was", tmp.c_str(), strerror(syncErr ? syncErr : closeErr), path.c_str());
            ::unlink(tmp.c_str()); return false;
        }
        if (rename(tmp.c_str(), path.c_str()) != 0) {
            logE("config: save failed, rename to %s: %s", path.c_str(), strerror(errno));
            ::unlink(tmp.c_str()); return false;
        }
        const size_t slash = path.find_last_of('/');
        const std::string dir = slash == std::string::npos ? "." : slash == 0 ? "/" : path.substr(0, slash);
        int dfd = ::open(dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        if (dfd >= 0) { ::fsync(dfd); ::close(dfd); }
        return true;
    }
};

// ======================= driver sanity =======================
// Fleet lesson (2026-07-09, the V4-deaf hunt): SDR++ silently loaded the
// stock Debian librtlsdr instead of the rtl-sdr-blog fork and the V4 ran
// ~10 dB desensitized with bogus gain/ppm behavior. The daemon logs which
// librtlsdr the loader actually mapped so a wrong-driver node is visible
// in one journal line instead of a day of RF archaeology.
static void logLoadedRtlsdr() {
    std::ifstream maps("/proc/self/maps");
    std::string line, found;
    while (std::getline(maps, line)) {
        if (line.find("librtlsdr") != std::string::npos) {
            size_t sl = line.find('/');
            if (sl != std::string::npos) { found = line.substr(sl); break; }
        }
    }
    if (found.empty()) logW("driver: no librtlsdr mapped yet (static link?)");
    else logI("driver: loaded %s", found.c_str());
}

// ======================= RTL-SDR source =======================
// Direct librtlsdr ownership — replaces SDR++'s rtl_sdr_source module.
// Serial-pinned open (never grab the ADS-B stick), tenths-dB gain list
// exposed as the same dB steps the bridge published.
class RtlSource {
public:
    // Self-heal contract: fatal device conditions call onFatal, which the
    // daemon wires to "log + exit nonzero" so systemd owns recovery.
    std::function<void(const char*)> onFatal;
    std::function<void(const uint8_t*, size_t)> onIq; // raw u8 IQ from the async loop

    bool open(const std::string& serial, int ppm, uint32_t sampleRate) {
        int count = rtlsdr_get_device_count();
        if (count <= 0) { logE("rtl: no devices on USB"); return false; }
        int index = -1;
        for (int i = 0; i < count; i++) {
            char mfg[256] = {0}, prod[256] = {0}, ser[256] = {0};
            rtlsdr_get_device_usb_strings(i, mfg, prod, ser);
            logI("rtl: device %d: %s %s serial=%s", i, mfg, prod, ser);
            if (serial == ser) index = i;
        }
        if (index < 0) {
            logE("rtl: serial %s not found among %d device(s) — refusing to guess (ADS-B stick protection)", serial.c_str(), count);
            return false;
        }
        if (rtlsdr_open(&dev, index) != 0) { dev = nullptr; logE("rtl: open(index %d) failed — device busy?", index); return false; }
        if (rtlsdr_set_sample_rate(dev, sampleRate) != 0) { logE("rtl: set_sample_rate(%u) failed", sampleRate); return false; }
        this->rate = sampleRate;
        // librtlsdr rejects ppm 0 with -2 ("same value") on some versions; ignore that
        if (ppm != 0) rtlsdr_set_freq_correction(dev, ppm);
        // gain list: librtlsdr gives tenths of dB; publish dB (matches the
        // 29-step list the bridge exposed, so saved gainIndex carries over)
        int n = rtlsdr_get_tuner_gains(dev, nullptr);
        if (n > 0) {
            std::vector<int> tenths(n);
            rtlsdr_get_tuner_gains(dev, tenths.data());
            gainStepsDb.clear();
            for (int t : tenths) gainStepsDb.push_back(t / 10.0f);
        }
        rtlsdr_set_tuner_gain_mode(dev, 1); // manual
        logI("rtl: opened serial=%s rate=%u ppm=%d gains=%d", serial.c_str(), sampleRate, ppm, (int)gainStepsDb.size());
        return true;
    }

    void closeDev() {
        stopStream();
        if (dev) { rtlsdr_close(dev); dev = nullptr; }
    }

    bool setCenterHz(double hz) {
        if (!dev) return false;
        return rtlsdr_set_center_freq(dev, (uint32_t)llround(hz)) == 0;
    }
    void setGainIndex(int idx) {
        if (!dev || gainStepsDb.empty()) return;
        idx = std::clamp(idx, 0, (int)gainStepsDb.size() - 1);
        curGainIdx = idx;
        rtlsdr_set_tuner_gain_mode(dev, 1);
        rtlsdr_set_tuner_gain(dev, (int)llround(gainStepsDb[idx] * 10.0f));
    }
    void setAgc(bool on) {
        if (!dev) return;
        rtlsdr_set_tuner_gain_mode(dev, on ? 0 : 1);
        rtlsdr_set_agc_mode(dev, on ? 1 : 0);
        // 2.1.2: in the R82xx driver (rtl-sdr-blog too), set_tuner_gain_mode(manual)
        // ALSO drops the tuner to its LOWEST gain — r82xx_set_gain(..., manual, 0).
        // Startup called setGainIndex() then setAgc(false), so every engine start
        // silently ran ~20 dB under the configured gain until something re-POSTed
        // /sdr/gain (STT session, 2 Oct: floor -68.9 dB at "idx 17", -57.9 after a
        // re-POST). Turning AGC off from the dashboard did the same. Re-apply ours.
        if (!on) setGainIndex(curGainIdx);
    }

    bool startStream() {
        if (!dev || streaming) return false;
        rtlsdr_reset_buffer(dev);
        stopRequested = false;
        streaming = true;
        readThread = std::thread([this]() {
            // 16 buffers × 64 KB ≈ 218 ms of IQ at 2.4 MS/s — smooth on a Pi
            int r = rtlsdr_read_async(dev, &RtlSource::asyncTrampoline, this, 16, 65536);
            streaming = false;
            if (!stopRequested) {
                // async loop ended on its own = device lost (USB drop / driver
                // hang). This is THE invisible failure of the v1 stack.
                if (onFatal) onFatal("rtlsdr_read_async ended unexpectedly (device lost?)");
                (void)r;
            }
        });
        logI("rtl: streaming started");
        return true;
    }

    void stopStream() {
        if (!streaming && !readThread.joinable()) return;
        stopRequested = true;
        if (dev) rtlsdr_cancel_async(dev);
        if (readThread.joinable()) readThread.join();
        streaming = false;
        logI("rtl: streaming stopped");
    }

    bool isStreaming() const { return streaming; }
    const std::vector<float>& gains() const { return gainStepsDb; }
    uint32_t sampleRate() const { return rate; }

private:
    static void asyncTrampoline(unsigned char* buf, uint32_t len, void* ctx) {
        RtlSource* self = (RtlSource*)ctx;
        if (self->onIq && !self->stopRequested) self->onIq(buf, len);
    }
    rtlsdr_dev_t* dev = nullptr;
    std::thread readThread;
    std::atomic<bool> streaming{false};
    std::atomic<bool> stopRequested{false};
    std::vector<float> gainStepsDb;
    int curGainIdx = 0;   // last gain index applied — setAgc(false) re-applies it (see setAgc)
    uint32_t rate = 2400000;
};

// ======================= DSP =======================
// FirDecimator, the channel power, the cutoff rule and the Classic audio chain live in dsp.hpp
// (engine 2.3.0) so the bench replay tool compiles the radio's own code. Moved byte-for-byte.
using pdsp::FirDecimator;

// ======================= live denoise (optional, v2.1.0) =======================
// AJ, 25 Sep 2026, after hearing DeepFilterNet3 on labelled clips: "almost crystal
// clear". The STT session measured it on EpsomPi — 1.36 ms mean per 10 ms frame,
// 14% of one Pi 5 core per listener, 0 of 5,987 frames late with STT running.
//
// ONE HARD RULE: LISTENERS ONLY. Denoised audio HALVES atc-stt's callsign accuracy
// (measured, 1,254 clips). So this never touches /sdr/audio itself — the stream the
// STT tap and flight capsules read stays exactly as it was. A browser opts in with
// /sdr/audio?denoise=1 and gets its OWN filtered copy, on its own worker thread.
//
// FAIL-SOFT, like everything else in this engine:
//   - the library is dlopen'd at runtime, never linked — a node without it builds
//     and runs exactly as before, and simply never offers denoise;
//   - before the engine loads it, a CHILD PROCESS loads it, builds a filter and
//     runs 20 frames. A wrong build for the CPU (the published binaries SIGBUS on
//     a Pi 5's 16 KB pages) kills the child, not the radio;
//   - a listener who asks when it is unavailable or full gets plain audio.
// Files (per node, per architecture — see atc-stt deploy/deepfilter-pi5.md):
//   /usr/local/lib/pilnk/libdf.so, /usr/local/share/pilnk/DeepFilterNet3_onnx.tar.gz
// (PILNK_DF_LIB / PILNK_DF_MODEL override, for testing.)
namespace dfn {
    typedef void*  (*create_t)(const char*, float, const char*);
    typedef size_t (*framelen_t)(void*);
    typedef float  (*process_t)(void*, float*, float*);
    typedef void   (*free_t)(void*);
    typedef char*  (*nextlog_t)(void*);
    typedef void   (*freelog_t)(char*);

    static const char* DEFAULT_LIB   = "/usr/local/lib/pilnk/libdf.so";
    static const char* DEFAULT_MODEL = "/usr/local/share/pilnk/DeepFilterNet3_onnx.tar.gz";
    static const float ATTEN_LIM_DB  = 100.0f;   // DFN's own default: no limit on suppression

    struct Api {
        std::string lib, model, why = "not probed";
        void* h = nullptr;
        create_t create = nullptr; framelen_t frameLen = nullptr;
        process_t process = nullptr; free_t destroy = nullptr;
        nextlog_t nextLog = nullptr; freelog_t freeLog = nullptr;   // optional
        bool ok = false;
    };
    static Api api;

    static bool fileExists(const std::string& p) {
        struct stat st;
        return !p.empty() && stat(p.c_str(), &st) == 0 && S_ISREG(st.st_mode);
    }

    static bool bindSyms(Api& a) {
        a.create   = (create_t)  dlsym(a.h, "df_create");
        a.frameLen = (framelen_t)dlsym(a.h, "df_get_frame_length");
        a.process  = (process_t) dlsym(a.h, "df_process_frame");
        a.destroy  = (free_t)    dlsym(a.h, "df_free");
        a.nextLog  = (nextlog_t) dlsym(a.h, "df_next_log_msg");
        a.freeLog  = (freelog_t) dlsym(a.h, "df_free_log_msg");
        return a.create && a.frameLen && a.process && a.destroy;
    }

    // The whole life of a filter, end to end. Run in the probe CHILD only.
    static int exercise(const std::string& lib, const std::string& model) {
        Api a;
        a.h = dlopen(lib.c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!a.h) return 10;
        if (!bindSyms(a)) return 11;
        void* st = a.create(model.c_str(), ATTEN_LIM_DB, "error");
        if (!st) return 12;
        size_t fl = a.frameLen(st);
        if (fl == 0 || fl > 4096) return 13;
        std::vector<float> in(fl, 0.0f), out(fl, 0.0f);
        for (int i = 0; i < 20; i++) a.process(st, in.data(), out.data());
        a.destroy(st);
        return 0;
    }

    // Called from main() BEFORE any thread exists, so fork() is safe.
    static void probe() {
        const char* el = getenv("PILNK_DF_LIB");
        const char* em = getenv("PILNK_DF_MODEL");
        api.lib   = (el && *el) ? el : DEFAULT_LIB;
        api.model = (em && *em) ? em : DEFAULT_MODEL;
        if (!fileExists(api.lib))   { api.why = "no library at " + api.lib;  logI("denoise: off (%s)", api.why.c_str()); return; }
        if (!fileExists(api.model)) { api.why = "no model at " + api.model; logI("denoise: off (%s)", api.why.c_str()); return; }
        fflush(stdout);
        pid_t pid = fork();
        if (pid < 0) { api.why = "probe could not fork"; logW("denoise: off (%s)", api.why.c_str()); return; }
        if (pid == 0) { alarm(40); _exit(exercise(api.lib, api.model)); }   // backstop only: the parent gives up at 30 s
        int status = 0; pid_t r = 0;
        for (int i = 0; i < 300 && (r = waitpid(pid, &status, WNOHANG)) == 0; i++) usleep(100000);
        if (r == 0) { kill(pid, SIGKILL); waitpid(pid, &status, 0); api.why = "probe timed out after 30 s"; }
        else if (WIFSIGNALED(status)) api.why = "probe crashed (signal " + std::to_string(WTERMSIG(status)) + ") - wrong build for this machine?";
        else if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) api.why = "probe failed (code " + std::to_string(WEXITSTATUS(status)) + ")";
        else {
            api.h = dlopen(api.lib.c_str(), RTLD_NOW | RTLD_LOCAL);
            if (!api.h) { const char* e = dlerror(); api.why = std::string("dlopen: ") + (e ? e : "?"); }
            else if (!bindSyms(api)) api.why = "library lacks the df_* C API";
            else { api.ok = true; api.why = ""; }
        }
        if (api.ok) logI("denoise: available for listeners (%s)", api.lib.c_str());
        else        logW("denoise: off - %s (the radio itself is unaffected)", api.why.c_str());
    }
}

// ======================= daemon =======================
class PilnkRadioDaemon {
public:
    PilnkRadioDaemon(Config& cfg) : cfg(cfg) {}

    // returns false if the server could not bind (port taken => refuse to
    // start, prevents an accidental sdrpp+pilnk_bridge double-run on :5656)
    // or if the configured dongle is absent (exit => systemd/udev retries).
    bool start() {
        if (!startServer()) return false;
        logLoadedRtlsdr();
        // Device-independent setup, safe with or without a dongle. onIq/onFatal are
        // only ever invoked while streaming, which cannot happen without a device.
        rtl.onFatal = [](const char* why) {
            logE("FATAL: %s — exiting so systemd restarts us", why);
            exit(2);
        };
        rtl.onIq = [this](const uint8_t* d, size_t n) { iqHandler(d, n); };
        initFFT();
        initDsp();
        // #114 BIND-FIRST, ACQUIRE-LATER. A node with no radio dongle used to EXIT
        // here ("serial not found"), so systemd crash-looped it every 5s and the
        // state was indistinguishable from a broken engine (not_listening). Now: if
        // the dongle is present, wire it up; if not, keep serving /sdr/status with
        // an empty rfGainSteps list — which app.py reports as the honest 'no_device'
        // — and wait for the dongle in the background. "No dongle fitted" is a calm,
        // truthful state, not a fault and not a crash-loop.
        if (rtl.open(cfg.serial, cfg.ppm, SAMPLE_RATE)) {
            wireDevice();
        } else {
            logW("rtl: dongle serial %s not present — serving as no_device, waiting for it (retry every 5s)", cfg.serial.c_str());
            acquireThread = std::thread(&PilnkRadioDaemon::acquireLoop, this);
        }
        return true;
    }

    // Everything that needs an OPEN device. Called once the dongle is in hand — at
    // startup if it was already there, or from acquireLoop the moment it appears.
    void wireDevice() {
        applyTuning();
        rtl.setGainIndex(cfg.gainIndex);
        rtl.setAgc(cfg.agc);
        // controlThread refreshes /sdr/status (rfGainSteps etc.). It starts ONLY
        // here, after open() has finished populating the gain list, so it can never
        // race open() for gainStepsDb. Guarded so a future reopen can't double-start.
        // #530: wireDevice() runs once per process (main thread, or the acquire thread after
        // the dongle appears). The ordering below relies on that.
        // #530: resume playback BEFORE the control thread exists. The other way round,
        // a listen/stop command arriving at startup ran rawStreamStarting() and
        // start/stopStream() on the control thread while this thread was still doing the
        // same (TSan, STT 2.1.5 re-check). Starting the thread afterwards orders it all.
        if (cfg.playing) {
            logI("consent was on (persisted) — resuming playback");
            rawStreamStarting();
            rtl.startStream();
        }
        if (!controlThread.joinable())
            controlThread = std::thread(&PilnkRadioDaemon::controlLoop, this);
    }

    // Background retry: open the configured dongle whenever it appears. This is the
    // whole point of #114 — the engine stays up as no_device and simply waits,
    // instead of exiting and being crash-looped by systemd.
    void acquireLoop() {
        while (!stopping) {
            for (int i = 0; i < 50 && !stopping; i++)   // ~5s, but wake fast on shutdown
                std::this_thread::sleep_for(std::chrono::milliseconds(100));
            if (stopping) break;
            if (rtl.open(cfg.serial, cfg.ppm, SAMPLE_RATE)) {
                logI("rtl: dongle serial %s appeared — wiring up", cfg.serial.c_str());
                wireDevice();
                return;
            }
        }
    }

    void stop() {
        stopping = true;
        if (acquireThread.joinable()) acquireThread.join();
        if (controlThread.joinable()) controlThread.join();
        rtl.closeDev();
        stopServer();
        freeFFT();
    }

    // ---- WS broadcast (called by FFT/audio producers; producers arrive in M2/M3) ----
    void broadcastFFT(const uint8_t* data, size_t len)   { fftFrameAccum.fetch_add(1, std::memory_order_relaxed); broadcast(fftSubs, data, len); }
    void broadcastAudio(const uint8_t* data, size_t len) {
        audioSampleAccum.fetch_add(len / sizeof(float), std::memory_order_relaxed);
        broadcast(audioSubs, data, len);                 // the raw stream: STT, capsules, plain listeners
        if (nDnSubs.load(std::memory_order_relaxed) > 0) // v2.1.0: a COPY for each denoised listener
            feedDenoise((const float*)data, len / sizeof(float));
    }

private:
    Config& cfg;
    std::atomic<bool> stopping{false};

    // -------- radio hardware + tuning layout --------
    // Hardware center sits below the VFO so the listening frequency is clear
    // of the RTL DC spike — same layout the SDR++ chain used (~950 kHz).
    static constexpr uint32_t SAMPLE_RATE = 2400000;
    static constexpr double   VFO_OFFSET  = 950000.0;
    RtlSource rtl;

    double hwCenterHz() const { return cfg.vfoHz - VFO_OFFSET; }

    bool applyTuning() {
        double c = hwCenterHz();
        bool ok = rtl.setCenterHz(c);
        if (!ok) logW("rtl: set_center_freq(%.0f) failed", c);
        curCenterHz.store(c);
        curSpanHz.store((double)SAMPLE_RATE);
        return ok;
    }

    // -------- FFT producer (ported from pilnk_bridge, adapted to u8 IQ) --------
    fftwf_complex* fftIn = nullptr;
    fftwf_complex* fftOut = nullptr;
    fftwf_plan fftPlan = nullptr;
    std::vector<float> window;
    int fillPos = 0;
    int skipRemaining = 0;
    std::atomic<double> curCenterHz{0};
    std::atomic<double> curSpanHz{0};
    std::atomic<int> nFftSubs{0};
    std::atomic<int> nAudioSubs{0};

    void initFFT() {
        window.resize(PILNK_FFT_SIZE);
        for (int i = 0; i < PILNK_FFT_SIZE; i++) {
            window[i] = (float)(0.42 - 0.5 * cos(2.0 * M_PI * i / (PILNK_FFT_SIZE - 1))
                                     + 0.08 * cos(4.0 * M_PI * i / (PILNK_FFT_SIZE - 1)));
        }
        fftIn  = fftwf_alloc_complex(PILNK_FFT_SIZE);
        fftOut = fftwf_alloc_complex(PILNK_FFT_SIZE);
        fftPlan = fftwf_plan_dft_1d(PILNK_FFT_SIZE, fftIn, fftOut, FFTW_FORWARD, FFTW_ESTIMATE);
        logI("fft: %d-point Blackman @ ~%d fps", PILNK_FFT_SIZE, (int)PILNK_FFT_RATE);
    }

    void freeFFT() {
        if (fftPlan) { fftwf_destroy_plan(fftPlan); fftPlan = nullptr; }
        if (fftIn)  { fftwf_free(fftIn);  fftIn = nullptr; }
        if (fftOut) { fftwf_free(fftOut); fftOut = nullptr; }
    }

    // called on the librtlsdr async thread with raw u8 IQ (I,Q interleaved)
    void iqHandler(const uint8_t* data, size_t len) {
        // v2.1.3: the dongle buffers ~218 ms of IQ while this thread is busy. Past
        // RAW_STALL_S between callbacks some may be gone, so the raw stream can't be
        // trusted as unbroken: close its readers rather than hand them a splice.
        const auto now = std::chrono::steady_clock::now();
        if (iqSeen && (nRawSubs.load(std::memory_order_relaxed) > 0 || nIqSubs.load(std::memory_order_relaxed) > 0)) {
            const double gap = std::chrono::duration<double>(now - lastIq).count();
            if (gap > RAW_STALL_S) {
                char why[96];
                snprintf(why, sizeof(why), "radio thread stalled %.0f ms - possible gap", gap * 1000.0);
                dropRawSubs(why, true);
            }
        }
        lastIq = now; iqSeen = true;
        // demod always runs while streaming — audio flows whenever playing,
        // independent of clients (v1 semantics; audioSps is the watchdog key)
        demodBlock(data, len);
        if (nFftSubs.load() == 0) { fillPos = 0; skipRemaining = 0; return; }
        size_t nSamp = len / 2;
        for (size_t i = 0; i < nSamp; i++) {
            if (skipRemaining > 0) { skipRemaining--; continue; }
            // u8 -> centered float; 127.4 matches the rtl-sdr DC convention
            float re = ((float)data[2*i]   - 127.4f) * (1.0f / 128.0f);
            float im = ((float)data[2*i+1] - 127.4f) * (1.0f / 128.0f);
            fftIn[fillPos][0] = re * window[fillPos];
            fftIn[fillPos][1] = im * window[fillPos];
            fillPos++;
            if (fillPos >= PILNK_FFT_SIZE) {
                computeAndBroadcastFFT();
                fillPos = 0;
                double span = curSpanHz.load();
                int skip = (int)(span / PILNK_FFT_RATE) - PILNK_FFT_SIZE;
                skipRemaining = skip > 0 ? skip : 0;
            }
        }
    }

    void computeAndBroadcastFFT() {
        fftwf_execute(fftPlan);
        const int N = PILNK_FFT_SIZE;
        std::vector<uint8_t> frame(8 + 8 + 4 + (size_t)N * 4);
        double center = curCenterHz.load();
        double span = curSpanHz.load();
        std::memcpy(frame.data(), &center, 8);
        std::memcpy(frame.data() + 8, &span, 8);
        uint32_t nb = (uint32_t)N;
        std::memcpy(frame.data() + 16, &nb, 4);
        float* outdb = (float*)(frame.data() + 20);
        for (int p = 0; p < N; p++) {
            int src = (p + N / 2) % N; // fftshift -> ascending -span/2 .. +span/2
            float re = fftOut[src][0], im = fftOut[src][1];
            float mag = sqrtf(re * re + im * im) / (float)N;
            outdb[p] = 20.0f * log10f(mag + 1e-12f);
        }
        broadcastFFT(frame.data(), frame.size());
    }

    void refreshSubCounts() { // call under subsMtx
        nFftSubs.store((int)fftSubs.size());
        nAudioSubs.store((int)audioSubs.size());
    }

    // -------- AM demod chain (milestone 3) --------
    //   2.4 MS/s complex ── NCO (-950 kHz, exact 19/48 of fs => 48-entry
    //   phasor table, zero drift, no per-sample trig) ── FIR ÷10 → 240 kS/s
    //   ── FIR ÷5 → 48 kS/s ── channel LPF (bw/2) ── squelch ── AM envelope
    //   ── DC block ── AGC ── float32 mono 48 kHz → broadcastAudio
    // Runs entirely on the librtlsdr async thread (light: ~50 MMAC/s total).
    static constexpr int AUDIO_RATE = 48000;
    static constexpr int AUDIO_CHUNK = 512;   // samples per WS frame (matches v1 packer)
    std::vector<float> ncoTab;                // 48 phasors (re,im interleaved)
    size_t ncoIdx = 0;
    FirDecimator dec1, dec2, chanFir;
    std::mutex chanMtx;                       // guards chanFir rebuild vs DSP use
    std::atomic<bool> sqEnabled{false};
    std::atomic<float> sqLevel{-50.0f};
    std::atomic<bool> sqAuto{false};          // v2.2.0: written by the control thread
    std::atomic<float> sqMargin{(float)SQ_MARGIN_DEF};
    std::atomic<bool> sqOpenNow{true};        // v2.2.0: the gate state on the last block
    float sqPowSmooth = 0.0f;                 // DSP thread only
    // Smoothed post-channel-filter power, published so the gain helper (and a
    // human tuning by hand) can see what the radio is actually hearing.
    // chanPowValid stays false until the DSP has run a block: a dead-silent
    // channel and "nothing has been measured yet" must not collapse into the
    // same number, so statusJson emits null rather than a floor value.
    std::atomic<bool>  chanPowValid{false};
    std::atomic<float> chanPowDb{0.0f};
    // v2.2.0 noise-floor tracker. sqWin and sqReadAcc belong to the DSP thread; the control
    // thread only raises sqFloorReset (and drops sqFloorValid when the radio stops).
    std::deque<float> sqWin;
    size_t sqReadAcc = 0;
    std::atomic<bool>  sqFloorValid{false};
    std::atomic<float> sqFloorDb{0.0f};
    std::atomic<bool>  sqFloorReset{false};
    // v2.2.0 auto gate state, DSP thread only. In off and fixed mode they follow the real gate
    // every block, so a switch into Auto starts from the gate that is in force.
    bool sqGateOpen = false;                  // closed until a block reaches T_open (off/fixed overwrite it every block)
    long long sqHangLeft = SQ_HANG_SAMPLES;
    unsigned long long sqOpenRun = 0;         // samples open without a break (includes the hang)
    // Same rank rule as the STT's _tune_floor: sort, take index floor(PCT * (n-1)).
    static float floorPercentile(const std::deque<float>& w) {
        std::vector<float> v(w.begin(), w.end());
        std::sort(v.begin(), v.end());
        return v[(size_t)(SQ_PCT * (double)(v.size() - 1))];
    }
    // Once per non-empty block, after chanDb is known. n = channel samples in the block.
    void floorStep(size_t n, float chanDb, bool feedOk) {
        if (sqFloorReset.exchange(false)) {
            sqWin.clear();
            sqReadAcc = 0;
            sqFloorValid.store(false, std::memory_order_relaxed);
        }
        sqReadAcc += n;
        for (; sqReadAcc >= SQ_READ_SAMPLES; sqReadAcc -= SQ_READ_SAMPLES) {
            if (!feedOk) continue;
            sqWin.push_back(chanDb);
            if (sqWin.size() > SQ_WIN) sqWin.pop_front();
        }
        if (sqWin.size() >= SQ_MIN_READINGS) {
            sqFloorDb.store(floorPercentile(sqWin), std::memory_order_relaxed);
            sqFloorValid.store(true, std::memory_order_relaxed);
        } else {
            sqFloorValid.store(false, std::memory_order_relaxed);
        }
    }
    pdsp::ClassicDemod classic;               // DC blocker + AGC + clip (dsp.hpp); DSP thread only
    std::vector<float> classicOut;            // its output for the current block
    // v2.3.0: Clean beside Classic. Classic always runs (its state never stops); Clean runs while
    // it is the demod or still fading out. The control thread publishes what it wants under
    // demodMtx and bumps demodGen; the DSP thread applies it at the next block. A demod change
    // crossfades over MIX_LEN samples; new options while Clean plays restart it and fade it in.
    static constexpr int MIX_LEN = 480;
    std::mutex demodMtx;
    bool demodWantClean = false, demodReconfig = false;   // guarded by demodMtx
    pdsp::CleanOptions demodWantOpts;                      // guarded by demodMtx
    std::atomic<uint64_t> demodGen{0};
    uint64_t demodGenSeen = 0;                // DSP thread
    pdsp::CleanDemod clean;                   // DSP thread
    pdsp::CleanOptions cleanOpts;             // DSP thread: what Clean is configured with
    std::vector<float> cleanOut;              // DSP thread
    bool cleanActive = false;                 // DSP thread: the output is moving to (or is) Clean
    int mixPos = 0;                           // DSP thread: 0 = Classic .. MIX_LEN = Clean
    int cleanFadePos = MIX_LEN;               // DSP thread: fade-in of a restarted Clean
    double cleanBw = 8000.0;                  // DSP thread: bandwidth Clean is set for
    std::atomic<double> chanBwNow{8000.0};    // rebuildChannelFilter publishes the bandwidth
    std::atomic<bool> cleanLockedA{false}, cleanHasA{false};
    // v2.3.1: /sdr/audio_raw carries Classic unless rawDemod is "follow" (then whatever the listeners
    // get). STT asked for this (22 Nov): their decoder was trained on Classic. A change crossfades
    // over MIX_LEN like a demod change, so a reader never sees a step.
    std::atomic<bool> rawFollowA{false};      // control thread writes, DSP thread reads once per block
    int rawMix = 0;                           // DSP thread: 0 = Classic .. MIX_LEN = what the listeners get
    std::atomic<float> cleanOffA{0.0f};
    std::vector<float> audioAcc;              // pending output samples

    // -------- v2.1.3: the unsquelched local tap, /sdr/audio_raw --------
    // For node-local readers (the STT) that find transmissions themselves: the same
    // float32 mono 48 kHz as /sdr/audio, taken AFTER the AGC and BEFORE the squelch gate
    // (and before denoise, which only ever runs on listener copies). Rules, from STT:
    //  - gap-free or closed: a reader is never skipped. Each reader has its own writer
    //    thread and queue, so a stuck one can't hold up the radio or the others; one that
    //    falls RAW_QMAX behind is closed. A stopped radio closes every reader, and so does
    //    a radio-thread stall long enough that the dongle may have dropped IQ.
    //  - a text frame {"sq":1|0,"n":N} first (state at sample 0) and at each squelch
    //    edge, N = sample index since that reader's first sample. sq mirrors the gate
    //    /sdr/audio applies (1 = passing). With squelch disabled it stays 1.
    //  - loopback peers only, no browser Origin, no proxy headers (handleWS). Captured
    //    ATC audio never leaves the node.
    struct RawClient {
        int fd = -1;
        bool started = false; uint64_t base = 0;  // DSP thread only
        std::mutex wmx;                           // one writer at a time: audio vs pongs
        std::mutex qmx;
        std::condition_variable qcv;
        std::deque<std::vector<uint8_t>> q;       // ready-made WS frames
        size_t qBytes = 0;
        std::atomic<bool> dead{false};
        std::thread worker;
        ~RawClient() { if (worker.joinable()) worker.detach(); }   // see DnClient
    };
    std::mutex rawMtx;                            // guards rawSubs + rawAccepting (never held while sending)
    std::vector<std::shared_ptr<RawClient>> rawSubs;
    bool rawAccepting = false;                    // true only while the radio streams
    std::atomic<int> nRawSubs{0};
    static constexpr int    RAW_MAX     = 4;
    static constexpr int    RAW_SNDBUF  = 192000;  // kernel doubles it: ~2 s of audio in the socket
    static constexpr size_t RAW_QMAX    = 384000;  // + ~2 s queued, then the reader is closed
    static constexpr double RAW_STALL_S = 0.15;    // the dongle holds 16 x 13.6 ms; past this, IQ may be gone
    std::vector<float> rawAcc;                // DSP thread: pending unsquelched samples
    uint64_t rawPushed = 0;                   // DSP thread: samples ever pushed into rawAcc
    bool rawOpenNow = true;                   // DSP thread: gate state of the newest block
    bool rawOpenEmit = true;                  // DSP thread: gate state at the next chunk to send
    std::deque<std::pair<uint64_t, bool>> rawEdges; // DSP thread: (sample index, open) not yet sent
    // -------- v2.3.0: the raw-signal tap, /sdr/iq (clean-audio bench) --------
    // dec2's output, 48 kHz complex BEFORE the channel filter, so a recording can be replayed
    // through any audio chain at any bandwidth. Same rules as the raw audio tap (loopback only,
    // gap-free or closed, a stop or stall closes every reader), with its own readers and queues.
    // Index i = dec2 samples since the engine started; it never resets, and samples lost at a
    // stop still count, so a recorder can tell a gap from a splice. Frames: text
    //   {"iq":1,"fs":48000,"i":I,"run":R,"utc":U,"sq":0|1,"set":SET} first,
    //   {"sq":0|1,"i":I} at each squelch edge (the first sample of the block the gate flipped on),
    //   {"set":SET,"i":I} after any applied control command,
    // and binary 512 complex samples (4096 B, float32 LE I,Q).
    std::mutex iqMtx;                             // guards iqSubs + iqAccepting (never held while sending)
    std::vector<std::shared_ptr<RawClient>> iqSubs;
    bool iqAccepting = false;
    std::atomic<int> nIqSubs{0};
    static constexpr int    IQ_MAX     = 2;
    static constexpr int    IQ_SNDBUF  = 384000;  // ~1 s in the socket (kernel doubles it)
    static constexpr size_t IQ_QMAX    = 768000;  // + ~2 s queued, then the reader is closed
    static constexpr size_t IQ_CHUNK   = 512;     // complex samples per binary frame
    uint64_t iqAbs = 0;                       // DSP thread: dec2 samples since the engine started
    std::vector<float> iqAcc;                 // DSP thread: pending complex samples (only while readers)
    uint64_t iqAccFirst = 0;                  // DSP thread: index of iqAcc[0]
    bool iqOpenNow = true, iqOpenEmit = true; // DSP thread: gate now / at the next chunk to send
    std::deque<std::pair<uint64_t, bool>> iqEdges;          // DSP thread: pending edges
    std::deque<std::pair<uint64_t, std::string>> iqSets;    // DSP thread: pending settings frames
    std::string iqSetCur;                     // DSP thread: the SET in force (for first frames)
    uint64_t iqSetGenSeen = 0;                // DSP thread
    std::mutex setMtx;                        // guards setStr
    std::string setStr;                       // control thread publishes SET here...
    std::atomic<uint64_t> setGen{0};          // ...and bumps this; the DSP thread copies on a change
    const long long runStart = (long long)time(nullptr);   // engine start, unix s
    bool iqSeen = false;                      // DSP thread (reset by the control thread before a start)
    std::chrono::steady_clock::time_point lastIq;
    std::vector<float> dspBufA, dspBufB, dspBufC; // reused work buffers

    void initDsp() {
        // NCO: shift +950 kHz (VFO sits above hw center) down to DC.
        // step = -2π·(950000/2400000) = -2π·19/48 → exactly periodic in 48.
        ncoTab.resize(48 * 2);
        for (int i = 0; i < 48; i++) {
            double ph = -2.0 * M_PI * 19.0 * i / 48.0;
            ncoTab[2*i]   = (float)cos(ph);
            ncoTab[2*i+1] = (float)sin(ph);
        }
        ncoIdx = 0;
        dec1.init(10, 64, 100000.0f / 2400000.0f);  // 2.4M -> 240k, cutoff 100 kHz
        dec2.init(5,  64, 20000.0f  / 240000.0f);   // 240k -> 48k,  cutoff 20 kHz
        rebuildChannelFilter(cfg.bandwidthHz);
        publishSettings();
        // v2.3.0: start in the configured demod at once (no fade at start)
        publishDemod();
        { std::lock_guard<std::mutex> lk(demodMtx); cleanOpts = demodWantOpts; cleanActive = demodWantClean; demodReconfig = false; }
        demodGenSeen = demodGen.load();
        cleanBw = cfg.bandwidthHz;
        clean.configure(cleanOpts, cleanBw);
        mixPos = cleanActive ? MIX_LEN : 0;
        cleanFadePos = MIX_LEN;
        rawFollowA.store(cfg.rawDemod == "follow");
        rawMix = rawFollowA.load() ? MIX_LEN : 0;
        sqEnabled.store(cfg.squelchEnabled);
        sqLevel.store((float)cfg.squelchLevel);
        sqAuto.store(cfg.squelchAuto);
        sqMargin.store((float)cfg.squelchMarginDb);
    }

    void rebuildChannelFilter(double bwHz) {
        chanBwNow.store(bwHz);
        double cutoff = pdsp::channelCutoffHz(bwHz);
        std::lock_guard<std::mutex> lk(chanMtx);
        chanFir.init(1, 101, (float)(cutoff / AUDIO_RATE));
        logI("dsp: channel LPF rebuilt (bw %.0f Hz, cutoff %.0f Hz)", bwHz, cutoff);
    }

    std::vector<float>* testCapture = nullptr; // --selftest audio tap
    std::vector<float>* testIq = nullptr;      // --selftest --dump: dec2's output (what /sdr/iq carries)

    // demod tap — called from iqHandler with the raw u8 block
    void demodBlock(const uint8_t* data, size_t len) {
        size_t nSamp = len / 2;
        dspBufA.resize(nSamp * 2);
        // u8 -> float with NCO rotation fused in one pass
        for (size_t i = 0; i < nSamp; i++) {
            float re = ((float)data[2*i]   - 127.4f) * (1.0f / 128.0f);
            float im = ((float)data[2*i+1] - 127.4f) * (1.0f / 128.0f);
            float cr = ncoTab[2*ncoIdx], ci = ncoTab[2*ncoIdx + 1];
            dspBufA[2*i]   = re * cr - im * ci;
            dspBufA[2*i+1] = re * ci + im * cr;
            ncoIdx = (ncoIdx + 1) % 48;
        }
        dspBufB.resize(nSamp / 10 * 2 + 4);
        size_t n1 = dec1.process(dspBufA.data(), nSamp, dspBufB.data());
        dspBufC.resize(n1 / 5 * 2 + 4);
        size_t n2 = dec2.process(dspBufB.data(), n1, dspBufC.data());
        dspBufA.resize(n2 * 2 + 4);
        size_t n3;
        { std::lock_guard<std::mutex> lk(chanMtx);
          n3 = chanFir.process(dspBufC.data(), n2, dspBufA.data()); }

        if (testIq) testIq->insert(testIq->end(), dspBufC.data(), dspBufC.data() + 2 * n2);

        // squelch: smoothed channel power in dBFS (post channel filter)
        float pow = pdsp::blockPower(dspBufA.data(), n3);
        sqPowSmooth += 0.2f * (pow - sqPowSmooth);
        // dB is computed unconditionally now. It used to be derived only when
        // squelch happened to be enabled and thrown away otherwise — the one
        // number a gain helper needs, calculated every block and discarded.
        const float chanDb = 10.0f * log10f(sqPowSmooth + 1e-12f);
        const bool sqOn = sqEnabled.load(std::memory_order_relaxed);
        const bool sqAutoOn = sqOn && sqAuto.load(std::memory_order_relaxed);
        bool muted = false;
        if (sqAutoOn) {   // spec 3.3: hysteresis + hang around a level learned from the floor
            const float T_open = autoOpenDb(sqFloorValid.load(std::memory_order_relaxed),
                                            sqFloorDb.load(std::memory_order_relaxed),
                                            sqMargin.load(std::memory_order_relaxed),
                                            sqLevel.load(std::memory_order_relaxed));
            const float T_close = T_open - SQ_HYST_DB;
            if (n3) {
                if (!sqGateOpen) {
                    if (chanDb >= T_open) { sqGateOpen = true; sqHangLeft = SQ_HANG_SAMPLES; sqOpenRun = 0; }
                } else if (chanDb >= T_close) {
                    sqHangLeft = SQ_HANG_SAMPLES;
                } else if ((sqHangLeft -= (long long)n3) <= 0) {
                    sqGateOpen = false;
                }
                if (sqGateOpen) sqOpenRun += n3; else sqOpenRun = 0;
            }
            muted = !sqGateOpen;
        } else {          // off and fixed: exactly 2.1.5
            if (sqOn)
                muted = chanDb < sqLevel.load(std::memory_order_relaxed);
            sqGateOpen = !muted;
            sqHangLeft = SQ_HANG_SAMPLES;
            sqOpenRun = 0;    // so re-enabling, or switching into Auto, starts a fresh open run
        }
        if (n3) {   // an empty block is not a measurement of silence
            chanPowDb.store(chanDb, std::memory_order_relaxed);
            chanPowValid.store(true, std::memory_order_relaxed);
            // spec 3.2: an open auto gate (a transmission) never feeds the floor, unless it has
            // been open 60 s without a break (the stuck-open release), or the floor is not valid
            // yet (warm-up: a stored level under the noise opens on hiss, and an unfed window would
            // keep it open for the whole 60 s).
            floorStep(n3, chanDb, !sqAutoOn || !sqGateOpen || sqOpenRun >= SQ_STUCK_SAMPLES
                                  || !sqFloorValid.load(std::memory_order_relaxed));
        }
        sqOpenNow.store(!muted, std::memory_order_relaxed);
        if (n3 && muted == rawOpenNow) {          // the gate flips at this block's first sample
            rawOpenNow = !muted;
            rawEdges.emplace_back(rawPushed + rawAcc.size(), rawOpenNow);
        }
        iqTapBlock(n2, n3, muted);

        // AM envelope -> DC block -> AGC -> clip (Classic, dsp.hpp)
        classicOut.resize(n3);
        classic.process(dspBufA.data(), n3, classicOut.data());
        // v2.3.0: Clean (dsp.hpp), when chosen or fading
        demodApplyPending();
        const bool cleanRun = cleanActive || mixPos > 0;
        const bool rawFollow = rawFollowA.load(std::memory_order_relaxed);
        if (cleanRun) {
            cleanOut.resize(n3);
            clean.process(dspBufA.data(), n3, !muted, cleanOut.data());
            cleanLockedA.store(clean.locked(), std::memory_order_relaxed);
            cleanHasA.store(clean.hasCarrier(), std::memory_order_relaxed);
            cleanOffA.store(clean.carrierHz(), std::memory_order_relaxed);
        }
        for (size_t i = 0; i < n3; i++) {
            float sc = classicOut[i];
            if (cleanRun) {      // exact Classic at mixPos 0, exact Clean at MIX_LEN (no arithmetic)
                float cl = cleanOut[i];
                if (cleanFadePos < MIX_LEN) cl *= (float)cleanFadePos++ / MIX_LEN;
                if (mixPos >= MIX_LEN) sc = cl;
                else if (mixPos > 0) { const float w = (float)mixPos / MIX_LEN; sc = (1.0f - w) * sc + w * cl; }
                if (cleanActive && mixPos < MIX_LEN) mixPos++;
                else if (!cleanActive && mixPos > 0) mixPos--;
            }
            audioAcc.push_back(muted ? 0.0f : sc);
            // exact Classic at rawMix 0, exactly the listeners' sample at MIX_LEN (no arithmetic)
            float rv = classicOut[i];
            if (rawMix >= MIX_LEN) rv = sc;
            else if (rawMix > 0) { const float w = (float)rawMix / MIX_LEN; rv = (1.0f - w) * rv + w * sc; }
            if (rawFollow && rawMix < MIX_LEN) rawMix++;
            else if (!rawFollow && rawMix > 0) rawMix--;
            rawAcc.push_back(rv);
        }

        // emit fixed 512-sample chunks (same cadence the v1 packer produced)
        size_t off = 0;
        while (audioAcc.size() - off >= AUDIO_CHUNK) {
            if (testCapture) testCapture->insert(testCapture->end(),
                                                 audioAcc.begin() + off, audioAcc.begin() + off + AUDIO_CHUNK);
            else broadcastAudio((const uint8_t*)(audioAcc.data() + off), AUDIO_CHUNK * sizeof(float));
            off += AUDIO_CHUNK;
        }
        if (off) audioAcc.erase(audioAcc.begin(), audioAcc.begin() + off);
        emitRaw();
    }

    // DSP thread. Queues every whole chunk in rawAcc for the raw readers, each preceded by
    // the squelch edges that fall inside it. Edges are consumed even with no readers.
    void emitRaw() {
        size_t off = 0;
        while (rawAcc.size() - off >= (size_t)AUDIO_CHUNK) {
            const uint64_t c0 = rawPushed + off, c1 = c0 + AUDIO_CHUNK;
            const bool openAtC0 = rawOpenEmit;
            std::vector<std::pair<uint64_t, bool>> edges;
            while (!rawEdges.empty() && rawEdges.front().first < c1) {
                edges.push_back(rawEdges.front());
                rawOpenEmit = rawEdges.front().second;
                rawEdges.pop_front();
            }
            if (!testCapture && nRawSubs.load(std::memory_order_relaxed) > 0)
                queueRaw(rawAcc.data() + off, c0, openAtC0, edges);
            off += AUDIO_CHUNK;
        }
        if (off) { rawAcc.erase(rawAcc.begin(), rawAcc.begin() + off); rawPushed += off; }
    }

    // DSP thread, once per block: keep the IQ tap's index, gate state and SET current, and queue
    // dspBufC (dec2's n2 samples) for the readers. With no reader only the index moves.
    void iqTapBlock(size_t n2, size_t n3, bool muted) {
        const uint64_t blk0 = iqAbs;
        iqAbs += n2;
        bool setChanged = false;
        if (setGen.load(std::memory_order_acquire) != iqSetGenSeen) {
            std::lock_guard<std::mutex> lk(setMtx);
            iqSetGenSeen = setGen.load(std::memory_order_relaxed);
            iqSetCur = setStr;
            setChanged = true;
        }
        if (testCapture || nIqSubs.load(std::memory_order_relaxed) == 0) {
            iqAcc.clear(); iqEdges.clear(); iqSets.clear();
            if (n3) iqOpenNow = !muted;
            iqOpenEmit = iqOpenNow;
            return;
        }
        if (iqAcc.empty()) iqAccFirst = blk0;
        if (n3 && muted == iqOpenNow) { iqOpenNow = !muted; iqEdges.emplace_back(blk0, iqOpenNow); }
        if (setChanged) iqSets.emplace_back(blk0, iqSetCur);
        iqAcc.insert(iqAcc.end(), dspBufC.data(), dspBufC.data() + 2 * n2);
        size_t off = 0;
        while (iqAcc.size() - off >= 2 * IQ_CHUNK) {
            const uint64_t c0 = iqAccFirst + off / 2, c1 = c0 + IQ_CHUNK;
            const bool openAtC0 = iqOpenEmit;
            std::vector<std::pair<uint64_t, std::string>> evs;   // text frames in index order
            std::vector<std::pair<uint64_t, bool>> edges;
            while (!iqEdges.empty() && iqEdges.front().first < c1) {
                edges.push_back(iqEdges.front());
                iqOpenEmit = iqEdges.front().second;
                iqEdges.pop_front();
            }
            std::vector<std::pair<uint64_t, std::string>> sets;
            while (!iqSets.empty() && iqSets.front().first < c1) { sets.push_back(std::move(iqSets.front())); iqSets.pop_front(); }
            queueIq(iqAcc.data() + off, c0, openAtC0, edges, sets);
            off += 2 * IQ_CHUNK;
        }
        if (off) { iqAcc.erase(iqAcc.begin(), iqAcc.begin() + off); iqAccFirst += off / 2; }
    }

    // DSP thread: copy only, never send. A reader too far behind is closed, never skipped.
    void queueIq(const float* chunk, uint64_t c0, bool openAtC0,
                 const std::vector<std::pair<uint64_t, bool>>& edges,
                 const std::vector<std::pair<uint64_t, std::string>>& sets) {
        std::lock_guard<std::mutex> lk(iqMtx);
        for (size_t i = 0; i < iqSubs.size();) {
            auto& c = iqSubs[i];
            std::vector<uint8_t> fr;
            size_t e = 0, k = 0;
            if (!c->started) {                // this reader's first sample is c0
                c->started = true; c->base = c0;
                bool st = openAtC0;
                while (e < edges.size() && edges[e].first == c0) st = edges[e++].second;
                while (k < sets.size() && sets[k].first == c0) k++;
                const double lag = (double)(iqAbs - c0) / AUDIO_RATE;
                const auto t0 = std::chrono::system_clock::now()
                              - std::chrono::microseconds((long long)(lag * 1e6));
                std::string first = "{\"iq\":1,\"fs\":" + std::to_string(AUDIO_RATE) + ",\"i\":" + std::to_string(c0)
                                  + ",\"run\":" + std::to_string(runStart) + ",\"utc\":\"" + utcIsoMs(t0)
                                  + "\",\"sq\":" + (st ? "1" : "0") + ",\"set\":" + (iqSetCur.empty() ? "{}" : iqSetCur) + "}";
                appendFrame(fr, 0x1, first.data(), first.size());
            }
            while (e < edges.size() || k < sets.size()) {   // merge by index; an edge first on a tie
                if (k >= sets.size() || (e < edges.size() && edges[e].first <= sets[k].first)) {
                    char txt[64];
                    int n = snprintf(txt, sizeof(txt), "{\"sq\":%d,\"i\":%llu}", edges[e].second ? 1 : 0,
                                     (unsigned long long)edges[e].first);
                    appendFrame(fr, 0x1, txt, (size_t)n); e++;
                } else {
                    std::string t = "{\"set\":" + sets[k].second + ",\"i\":" + std::to_string(sets[k].first) + "}";
                    appendFrame(fr, 0x1, t.data(), t.size()); k++;
                }
            }
            appendFrame(fr, 0x2, chunk, IQ_CHUNK * 2 * sizeof(float));
            bool full;
            { std::lock_guard<std::mutex> ql(c->qmx);
              full = c->qBytes + fr.size() > IQ_QMAX;
              if (!full) { c->qBytes += fr.size(); c->q.push_back(std::move(fr)); } }
            if (full || c->dead.load()) {
                if (full) logW("iq tap: a reader fell %zu bytes behind - closing it (gap-free or closed)", IQ_QMAX);
                c->dead = true; c->qcv.notify_all();
                shutdown(c->fd, SHUT_RDWR);   // handleWS owns the fd and closes it once
                iqSubs.erase(iqSubs.begin() + i);
            } else { c->qcv.notify_one(); i++; }
        }
        nIqSubs.store((int)iqSubs.size());
    }

    void dropIqSubs(const char* why, bool accepting) {
        std::lock_guard<std::mutex> lk(iqMtx);
        iqAccepting = accepting;
        if (!iqSubs.empty()) logW("iq tap: closing %d reader(s): %s", (int)iqSubs.size(), why);
        for (auto& c : iqSubs) { c->dead = true; c->qcv.notify_all(); shutdown(c->fd, SHUT_RDWR); }
        iqSubs.clear();
        nIqSubs.store(0);
    }

    // Control thread: what the DSP thread should play. reconfig: the options changed.
    void publishDemod(bool reconfig = false) {
        pdsp::CleanOptions o; std::string err;
        if (!pdsp::CleanOptions::parse(cfg.cleanOptions, o, err)) o = pdsp::CleanOptions();
        std::lock_guard<std::mutex> lk(demodMtx);
        demodWantClean = cfg.demod == "clean";
        demodWantOpts = o;
        if (reconfig) demodReconfig = true;
        demodGen.fetch_add(1, std::memory_order_release);
    }

    // DSP thread, once per block: take up a new demod / new options / a new bandwidth.
    void demodApplyPending() {
        const double bw = chanBwNow.load(std::memory_order_relaxed);
        if (bw != cleanBw) { cleanBw = bw; clean.setBandwidth(bw); }
        if (demodGen.load(std::memory_order_acquire) == demodGenSeen) return;
        bool want, reconf; pdsp::CleanOptions o;
        { std::lock_guard<std::mutex> lk(demodMtx);
          demodGenSeen = demodGen.load(std::memory_order_relaxed);
          want = demodWantClean; reconf = demodReconfig; o = demodWantOpts; demodReconfig = false; }
        if (want && !cleanActive) {                    // switching to Clean: a fresh start, crossfaded in
            cleanOpts = o; clean.configure(cleanOpts, cleanBw); cleanFadePos = MIX_LEN;
        } else if (want && reconf) {                   // new options while Clean plays: restart, fade in from 0
            cleanOpts = o; clean.configure(cleanOpts, cleanBw); cleanFadePos = 0;
        } else if (reconf) {
            cleanOpts = o;                             // used at the next switch
        }
        cleanActive = want;
    }

    // Control thread: publish the settings in force for the IQ tap's SET frames.
    void publishSettings() {
        std::string js = settingsJson().dump();
        std::lock_guard<std::mutex> lk(setMtx);
        setStr = std::move(js);
        setGen.fetch_add(1, std::memory_order_release);
    }

    static void appendFrame(std::vector<uint8_t>& out, uint8_t op, const void* data, size_t len) {
        const uint64_t L = len;
        out.push_back(0x80 | op);
        if (L < 126) out.push_back((uint8_t)L);
        else if (L <= 0xFFFF) { out.push_back(126); out.push_back((L >> 8) & 0xFF); out.push_back(L & 0xFF); }
        else { out.push_back(127); for (int i = 0; i < 8; i++) out.push_back((L >> (8 * (7 - i))) & 0xFF); }
        const uint8_t* p = (const uint8_t*)data;
        out.insert(out.end(), p, p + len);
    }

    // DSP thread: copy only, never send. A reader too far behind is closed, never skipped.
    void queueRaw(const float* chunk, uint64_t c0, bool openAtC0,
                  const std::vector<std::pair<uint64_t, bool>>& edges) {
        std::lock_guard<std::mutex> lk(rawMtx);
        for (size_t i = 0; i < rawSubs.size();) {
            auto& c = rawSubs[i];
            std::vector<uint8_t> fr;
            char txt[48];
            size_t e = 0;
            if (!c->started) {                // this reader's sample 0 is c0
                c->started = true; c->base = c0;
                bool st = openAtC0;
                while (e < edges.size() && edges[e].first == c0) st = edges[e++].second;
                int n = snprintf(txt, sizeof(txt), "{\"sq\":%d,\"n\":0}", st ? 1 : 0);
                appendFrame(fr, 0x1, txt, (size_t)n);
            }
            for (; e < edges.size(); e++) {
                int n = snprintf(txt, sizeof(txt), "{\"sq\":%d,\"n\":%llu}", edges[e].second ? 1 : 0,
                                 (unsigned long long)(edges[e].first - c->base));
                appendFrame(fr, 0x1, txt, (size_t)n);
            }
            appendFrame(fr, 0x2, chunk, AUDIO_CHUNK * sizeof(float));
            bool full;
            { std::lock_guard<std::mutex> ql(c->qmx);
              full = c->qBytes + fr.size() > RAW_QMAX;
              if (!full) { c->qBytes += fr.size(); c->q.push_back(std::move(fr)); } }
            if (full || c->dead.load()) {
                if (full) logW("raw tap: a reader fell %zu bytes behind - closing it (gap-free or closed)", RAW_QMAX);
                c->dead = true; c->qcv.notify_all();
                shutdown(c->fd, SHUT_RDWR);   // handleWS owns the fd and closes it once
                rawSubs.erase(rawSubs.begin() + i);
            } else { c->qcv.notify_one(); i++; }
        }
        nRawSubs.store((int)rawSubs.size());
    }

    void rawWorker(std::shared_ptr<RawClient> c) {
        while (!c->dead.load() && running) {
            std::vector<uint8_t> fr;
            {
                std::unique_lock<std::mutex> lk(c->qmx);
                c->qcv.wait_for(lk, std::chrono::milliseconds(250),
                                [&]{ return !c->q.empty() || c->dead.load(); });
                if (c->q.empty()) continue;
                fr.swap(c->q.front()); c->q.pop_front();
                c->qBytes -= fr.size();
            }
            std::lock_guard<std::mutex> wl(c->wmx);
            if (!sendAll(c->fd, fr.data(), fr.size())) break;
        }
        c->dead = true;
        shutdown(c->fd, SHUT_RDWR);           // wakes handleWS's recv; it closes the fd
    }

    // Close every raw reader. accepting=false: the radio has stopped, refuse new readers
    // until it streams again. accepting=true: a possible gap - readers reconnect at once.
    // v2.3.0: the IQ tap follows the same stop/stall rules, so this closes its readers too.
    void dropRawSubs(const char* why, bool accepting) {
        {
            std::lock_guard<std::mutex> lk(rawMtx);
            rawAccepting = accepting;
            if (!rawSubs.empty()) logW("raw tap: closing %d reader(s): %s", (int)rawSubs.size(), why);
            for (auto& c : rawSubs) { c->dead = true; c->qcv.notify_all(); shutdown(c->fd, SHUT_RDWR); }
            rawSubs.clear();
            nRawSubs.store(0);
        }
        dropIqSubs(why, accepting);
    }
    void rawStreamStarting() {                // control/acquire thread, before rtl.startStream()
        iqSeen = false;
        { std::lock_guard<std::mutex> lk(rawMtx); rawAccepting = true; }
        std::lock_guard<std::mutex> lk(iqMtx);
        iqAccepting = true;
    }

public:
    // ---- DSP self-test (no hardware): synthesize a textbook AM signal at the
    // VFO offset and demodulate it through the real chain. Fleet installers
    // run `pilnkradio --selftest` to validate DSP on any node, no antenna.
    // Returns 0 on PASS.
    // --dump DIR (v2.3.0) also writes DIR/iq.cf32 (dec2's output, exactly what /sdr/iq carries),
    // DIR/iq.json (its recorder sidecar) and DIR/classic.f32 (the samples analysed below), so the
    // bench replay can be checked against the radio sample for sample. Exit codes are unchanged.
    int selfTest(const std::string& dumpDir = "") {
        // 2 s of u8 IQ at 2.4 MS/s: carrier at +950 kHz (the VFO slot),
        // 30% AM by a 1 kHz tone, amplitude 0.5 FS + light noise floor
        const size_t N = 2 * SAMPLE_RATE;
        std::vector<uint8_t> iq(N * 2);
        double ph = 0.0, phStep = 2.0 * M_PI * (VFO_OFFSET / (double)SAMPLE_RATE);
        uint32_t rng = 0x12345678;
        for (size_t i = 0; i < N; i++) {
            double t = (double)i / SAMPLE_RATE;
            double env = 0.5 * (1.0 + 0.3 * sin(2.0 * M_PI * 1000.0 * t));
            rng = rng * 1664525u + 1013904223u;
            double nz = ((int)(rng >> 16 & 0xFF) - 128) / 128.0 * 0.01;
            iq[2*i]   = (uint8_t)std::clamp(127.4 + 128.0 * (env * cos(ph) + nz), 0.0, 255.0);
            iq[2*i+1] = (uint8_t)std::clamp(127.4 + 128.0 * (env * sin(ph) + nz), 0.0, 255.0);
            ph += phStep;
        }
        // one pass of the whole chain; clean = the output is Clean from the first sample
        auto pass = [&](bool useClean, std::vector<float>& out, std::vector<float>* iqDump) {
            initDsp();
            audioAcc.clear(); rawAcc.clear(); rawEdges.clear();   // a pass starts empty (the first one is anyway)
            if (useClean) { cleanActive = true; clean.configure(cleanOpts = pdsp::CleanOptions(), cleanBw); mixPos = MIX_LEN; cleanFadePos = MIX_LEN; }
            else { cleanActive = false; mixPos = 0; }   // v2.3.2: initDsp() starts in the default (Clean); this pass is Classic
            testCapture = &out;
            testIq = iqDump;
            for (size_t off = 0; off < N * 2; off += 65536)
                demodBlock(iq.data() + off, std::min((size_t)65536, N * 2 - off));
            testCapture = nullptr;
            testIq = nullptr;
        };
        // analyze the last second (AGC/DC settled): Goertzel at 1 kHz vs total
        auto judge = [&](const std::vector<float>& out, const char* label) {
            if (out.size() < AUDIO_RATE) { logE("selftest%s: only %zu audio samples out", label, out.size()); return false; }
            const float* x = out.data() + (out.size() - AUDIO_RATE);
            const int n = AUDIO_RATE;
            double total = 0.0;
            for (int i = 0; i < n; i++) total += (double)x[i] * x[i];
            double w = 2.0 * M_PI * 1000.0 / AUDIO_RATE, c = 2.0 * cos(w);
            double s0 = 0, s1 = 0, s2 = 0;
            for (int i = 0; i < n; i++) { s0 = x[i] + c * s1 - s2; s2 = s1; s1 = s0; }
            // |X(1kHz)|² = s1²+s2²−c·s1·s2; a real tone of amplitude A gives
            // |X| = A·n/2, so per-sample tone power A²/2 = 2·|X|²/n²
            double tonePow = (s1*s1 + s2*s2 - c*s1*s2) * 2.0 / ((double)n * n);
            double toneFrac = tonePow / (total / n + 1e-12);
            double rate = out.size() / 2.0;
            logI("selftest%s: %zu samples (%.0f sps), 1 kHz tone fraction %.3f", label, out.size(), rate, toneFrac);
            bool ok = toneFrac > 0.90 && rate > 47000 && rate < 49000;
            logLine(ok ? "INF" : "ERR", "selftest%s: %s", label, ok ? "PASS — demod chain produces a clean 1 kHz tone" : "FAIL");
            return ok;
        };
        std::vector<float> out, iqDump, outClean;
        pass(false, out, dumpDir.empty() ? nullptr : &iqDump);      // Classic: exactly as 2.2.0
        pass(true, outClean, nullptr);                              // v2.3.0: the same signal through Clean
        if (!dumpDir.empty() && !writeSelftestDump(dumpDir, iqDump, out, outClean)) return 1;
        const bool okClassic = judge(out, "");
        const bool okClean = judge(outClean, " (clean)");
        return okClassic && okClean ? 0 : 1;
    }

    // The settings in force, in the shape the IQ tap's frames and the recorder's sidecars carry.
    json settingsJson() const {
        return json{{"freq", (long long)llround(cfg.vfoHz)}, {"bw", cfg.bandwidthHz}, {"gain", cfg.gainIndex},
                    {"agc", cfg.agc}, {"ppm", cfg.ppm}, {"sqEnabled", cfg.squelchEnabled},
                    {"sqAuto", cfg.squelchAuto}, {"sqLevel", cfg.squelchLevel}, {"sqMargin", cfg.squelchMarginDb},
                    {"demod", cfg.demod}, {"cleanOptions", cfg.cleanOptions}};
    }

    static std::string utcIsoMs(std::chrono::system_clock::time_point tp) {
        const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(tp.time_since_epoch()).count();
        const time_t sec = (time_t)(ms / 1000);
        struct tm tmv; gmtime_r(&sec, &tmv);
        char b[64];
        snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ", tmv.tm_year + 1900, tmv.tm_mon + 1,
                 tmv.tm_mday, tmv.tm_hour, tmv.tm_min, tmv.tm_sec, (int)(ms % 1000));
        return b;
    }

    static bool writeBytes(const std::string& path, const void* p, size_t n) {
        std::ofstream f(path, std::ios::binary | std::ios::trunc);
        if (!f) return false;
        f.write((const char*)p, (std::streamsize)n);
        return (bool)f;
    }

    bool writeSelftestDump(const std::string& dir, const std::vector<float>& iqv, const std::vector<float>& audio,
                           const std::vector<float>& audioClean) {
        mkdir(dir.c_str(), 0755);   // may already exist
        const size_t nIq = iqv.size() / 2;
        json side = {{"format", "cf32le"}, {"fs", AUDIO_RATE}, {"first", 0}, {"n", nIq},
                     {"utc", utcIsoMs(std::chrono::system_clock::now())}, {"run", 0}, {"set", settingsJson()},
                     {"sq0", 1}, {"edges", json::array()}, {"mode", "all"}, {"complete", true}};
        const std::string js = side.dump() + "\n";
        if (!writeBytes(dir + "/iq.cf32", iqv.data(), iqv.size() * sizeof(float))
            || !writeBytes(dir + "/iq.json", js.data(), js.size())
            || !writeBytes(dir + "/classic.f32", audio.data(), audio.size() * sizeof(float))
            || !writeBytes(dir + "/clean.f32", audioClean.data(), audioClean.size() * sizeof(float))) {
            logE("selftest: cannot write the dump to %s: %s", dir.c_str(), strerror(errno));
            return false;
        }
        logI("selftest: dump written to %s (%zu IQ samples, %zu audio samples)", dir.c_str(), nIq, audio.size());
        return true;
    }

private:

    // -------- control command queue (drained on the control thread) --------
    // Same queue shape as the bridge; the drain no longer needs a GUI thread —
    // that constraint (and the whole Xvfb requirement) dies with SDR++.
    struct Command {
        enum Type { FREQ, MODE, BANDWIDTH, PLAYING, SQUELCH_MODE, SQUELCH_LEVEL, GAIN_INDEX, AGC, SQUELCH_AUTO, SQUELCH_MARGIN,
                    DEMOD, CLEAN_OPTIONS, RAW_DEMOD } type;   // v2.3.0: DEMOD, CLEAN_OPTIONS; v2.3.1: RAW_DEMOD (sval)
        double dval = 0; int ival = 0; bool bval = false;
        std::string sval;
    };
    std::mutex cmdMtx;
    std::deque<Command> cmdQueue;

    struct StatusSnapshot {
        double centerHz = 0, vfoHz = 0, bandwidthHz = 0;
        int mode = PILNK_MODE_AM;
        bool playing = false;
        int audioSampleRate = 48000;
        bool squelchEnabled = false;
        float squelchLevel = -50.0f;
        bool  squelchAuto = false;       // v2.2.0
        float squelchMarginDb = (float)SQ_MARGIN_DEF;
        float squelchThresholdDb = -50.0f;
        bool  squelchOpen = true;
        std::string demod = "classic", cleanOptions;   // v2.3.0
        std::string rawDemod = "classic";               // v2.3.1
        bool demodSet = false;                          // v2.3.2
        std::vector<float> rfGainSteps;  // empty until a device is open (M2) —
                                         // deliberately keeps the "no device"
                                         // tell the tab/watchdog key on
        int rfGainIndex = 0;
        bool rfAgc = false;
        int fftFps = 0;
        int audioSps = 0;
        bool  channelPowerValid = false; // false => statusJson emits null
        float channelPowerDb = 0.0f;     // post-channel-filter power, dBFS
        bool  noiseFloorValid = false;   // false => statusJson emits null
        float noiseFloorDb = 0.0f;       // learned noise floor, dBFS
    };
    std::mutex statusMtx;
    StatusSnapshot status;

    void enqueue(const Command& c) {
        std::lock_guard<std::mutex> lk(cmdMtx);
        cmdQueue.push_back(c);
    }
    void enqueueAll(const std::vector<Command>& cs) {   // one request = one batch, applied in one cycle
        std::lock_guard<std::mutex> lk(cmdMtx);
        for (auto& c : cs) cmdQueue.push_back(c);
    }

    // -------- control thread: drain commands, refresh status, sample flow --------
    std::thread controlThread;
    std::thread acquireThread;   // #114: background wait-for-dongle when none is present at startup

    void controlLoop() {
        // v2.1.5 (review I1): the deaf clock starts when the radio does. Without this the first
        // window ran from object construction, so a dongle that turned up late (#114's background
        // wait) looked like >10 s of silence and the engine killed itself the moment it appeared.
        flowSampleTime = std::chrono::steady_clock::now();
        zeroFlowSecs = 0.0;
        while (!stopping) {
            processCommands();
            refreshStatus();
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
        }
    }

    void processCommands() {
        std::deque<Command> local;
        { std::lock_guard<std::mutex> lk(cmdMtx); local.swap(cmdQueue); }
        if (local.empty()) return;
        for (auto& c : local) {
            switch (c.type) {
                case Command::PLAYING:
                    cfg.playing = c.bval;
                    if (c.bval && !rtl.isStreaming()) rawStreamStarting();
                    if (c.bval && !rtl.isStreaming()) sqFloorReset.store(true);   // not on a redundant LISTEN
                    if (c.bval) rtl.startStream(); else rtl.stopStream();
                    if (c.bval && !rtl.isStreaming()) dropRawSubs("radio did not start", false);
                    // demodBlock only runs while the stream does, so a stopped
                    // radio would otherwise keep publishing its last reading
                    // as though it were current. Go back to "not measured".
                    if (!c.bval) chanPowValid.store(false, std::memory_order_relaxed);
                    if (!c.bval) sqFloorValid.store(false, std::memory_order_relaxed);
                    if (!c.bval) {                    // DSP thread is joined: its state is ours now
                        dropRawSubs("radio stopped", false);
                        rawAcc.clear(); rawEdges.clear(); rawOpenEmit = rawOpenNow;
                        iqAcc.clear(); iqEdges.clear(); iqSets.clear(); iqOpenEmit = iqOpenNow;
                        iqAbs += AUDIO_RATE;   // a stop is a gap: i jumps 1 s, so nothing can look contiguous across it
                        sqGateOpen = false; sqOpenRun = 0; sqHangLeft = SQ_HANG_SAMPLES;   // a start begins closed
                    }
                    logI("control: playing -> %s", c.bval ? "true" : "false");
                    break;
                case Command::FREQ: {
                    // v2.1.5 (audit item 3): if the tuner refuses, put the old frequency back -
                    // in the hardware, in status and on disk - instead of saving one we are not on.
                    const double was = cfg.vfoHz;
                    sqFloorReset.store(true);
                    cfg.vfoHz = c.dval;
                    if (applyTuning()) {
                        logI("control: vfo -> %.0f Hz", c.dval);
                    } else {
                        cfg.vfoHz = was;
                        applyTuning();
                        logW("control: vfo %.0f Hz refused by the tuner - staying on %.0f Hz", c.dval, was);
                    }
                    break;
                }
                case Command::MODE:
                    cfg.mode = modeToString(c.ival);
                    break;
                case Command::BANDWIDTH:
                    cfg.bandwidthHz = c.dval;
                    sqFloorReset.store(true);
                    rebuildChannelFilter(c.dval);
                    break;
                case Command::SQUELCH_MODE:
                    cfg.squelchEnabled = c.bval;
                    sqEnabled.store(c.bval);
                    break;
                case Command::SQUELCH_LEVEL:
                    cfg.squelchLevel = std::clamp(c.dval, -100.0, 0.0);
                    sqLevel.store((float)cfg.squelchLevel);
                    break;
                case Command::SQUELCH_AUTO:
                    cfg.squelchAuto = c.bval;
                    sqAuto.store(c.bval);
                    break;
                case Command::SQUELCH_MARGIN:
                    cfg.squelchMarginDb = std::clamp(c.dval, SQ_MARGIN_MIN, SQ_MARGIN_MAX);
                    sqMargin.store((float)cfg.squelchMarginDb);
                    break;
                case Command::GAIN_INDEX:
                    cfg.gainIndex = std::clamp(c.ival, 0, std::max(0, (int)rtl.gains().size() - 1));
                    sqFloorReset.store(true);
                    rtl.setGainIndex(cfg.gainIndex);
                    break;
                case Command::AGC:
                    cfg.agc = c.bval;
                    sqFloorReset.store(true);
                    rtl.setAgc(c.bval);
                    break;
                case Command::DEMOD:
                    if (cfg.demod != c.sval) logI("control: demod -> %s", c.sval.c_str());
                    cfg.demod = c.sval;
                    cfg.demodSet = true;                 // v2.3.2: a pick is a real choice (load() has already marked the file; kept explicit)
                    publishDemod();
                    break;
                case Command::CLEAN_OPTIONS:
                    if (cfg.cleanOptions != c.sval) logI("control: clean options -> %s", c.sval.c_str());
                    cfg.cleanOptions = c.sval;
                    publishDemod(true);
                    break;
                case Command::RAW_DEMOD:
                    if (cfg.rawDemod != c.sval) logI("control: raw tap -> %s", c.sval.c_str());
                    cfg.rawDemod = c.sval;
                    rawFollowA.store(c.sval == "follow");
                    break;
            }
        }
        cfg.save(); // persist every applied change (incl. consent)
        publishSettings();   // v2.3.0: the IQ tap sends a settings frame at the next block
    }

    void refreshStatus() {
        StatusSnapshot s;
        s.vfoHz = cfg.vfoHz;
        s.centerHz = hwCenterHz();
        s.bandwidthHz = cfg.bandwidthHz;
        s.mode = modeFromString(cfg.mode);
        s.playing = cfg.playing;
        s.squelchEnabled = cfg.squelchEnabled;
        s.squelchLevel = (float)cfg.squelchLevel;
        s.squelchAuto = cfg.squelchAuto;
        s.squelchMarginDb = (float)cfg.squelchMarginDb;
        s.demod = cfg.demod;
        s.cleanOptions = cfg.cleanOptions;
        s.rawDemod = cfg.rawDemod;
        s.demodSet = cfg.demodSet;
        // The floor is read once, so noiseFloorDb and an auto threshold in the same status agree.
        const bool  floorValid = sqFloorValid.load(std::memory_order_relaxed);
        const float floorDb    = sqFloorDb.load(std::memory_order_relaxed);
        // Fixed mode: the configured level. Auto mode: the DSP's formula (autoOpenDb) worked out
        // here, so it is defined and current even while stopped (no DSP block runs then).
        // Disabled: statusJson reports null.
        s.squelchThresholdDb = !cfg.squelchAuto
            ? (float)cfg.squelchLevel
            : autoOpenDb(floorValid, floorDb, (float)cfg.squelchMarginDb, (float)cfg.squelchLevel);
        s.squelchOpen = !cfg.squelchEnabled || sqOpenNow.load(std::memory_order_relaxed);
        s.rfGainIndex = cfg.gainIndex;
        s.rfAgc = cfg.agc;
        s.rfGainSteps = rtl.gains(); // empty list = no device: the tell the
                                     // tab/watchdog key on stays truthful
        s.channelPowerValid = chanPowValid.load(std::memory_order_relaxed);
        s.channelPowerDb    = chanPowDb.load(std::memory_order_relaxed);
        s.noiseFloorValid   = floorValid;
        s.noiseFloorDb      = floorDb;
        sampleFlow(s);
        { std::lock_guard<std::mutex> lk(statusMtx); status = s; }
    }

    std::string statusJson() {
        StatusSnapshot s;
        { std::lock_guard<std::mutex> lk(statusMtx); s = status; }
        json j;
        j["centerHz"] = s.centerHz;
        j["vfoHz"] = s.vfoHz;
        j["mode"] = s.mode >= 0 ? modeToString(s.mode) : "";
        j["bandwidthHz"] = s.bandwidthHz;
        j["playing"] = s.playing;
        j["audioSampleRate"] = s.audioSampleRate;
        j["squelchEnabled"] = s.squelchEnabled;
        j["squelchLevel"] = s.squelchLevel;
        j["squelchAuto"] = s.squelchAuto;
        j["squelchMarginDb"] = s.squelchMarginDb;
        // null when squelch is off: there is no threshold to report
        if (s.squelchEnabled) j["squelchThresholdDb"] = s.squelchThresholdDb;
        else                  j["squelchThresholdDb"] = nullptr;
        j["squelchOpen"] = s.squelchOpen;
        j["rfGainSteps"] = s.rfGainSteps;
        j["rfGainIndex"] = s.rfGainIndex;
        j["rfAgc"] = s.rfAgc;
        j["fftFps"] = s.fftFps;
        j["audioSps"] = s.audioSps;
        // null, never a floor value: "quiet" and "not measured" stay distinct
        if (s.channelPowerValid) j["channelPowerDb"] = s.channelPowerDb;
        else                     j["channelPowerDb"] = nullptr;
        if (s.noiseFloorValid) j["noiseFloorDb"] = s.noiseFloorDb;
        else                   j["noiseFloorDb"] = nullptr;
        // WHO is answering on this port, and which build. A node can have the
        // current binary installed while a DIFFERENT program holds :5656 —
        // sdrpp did exactly that on LINKLABS for 28 days, serving /sdr/status
        // the whole time while pilnkradio failed to bind 393,391 times. From
        // outside, the two were indistinguishable. These two keys make "is this
        // node running the current engine?" a single curl, fleet-wide.
        j["engine"]  = "pilnkradio";
        j["version"] = PILNKRADIO_VERSION;
        // v2.1.0: whether a listener can ask for /sdr/audio?denoise=1, and if not, why.
        json dn = { {"available", dfn::api.ok}, {"clients", nDnSubs.load()}, {"max", DN_MAX} };
        if (!dfn::api.ok) dn["why"] = dfn::api.why;
        j["denoise"] = dn;
        // v2.1.3: the local unsquelched tap (/sdr/audio_raw, loopback only)
        // v2.3.1: and which chain it carries (rawDemod "classic" = always Classic, "follow" = demod)
        j["rawTap"] = { {"clients", nRawSubs.load()}, {"max", RAW_MAX},
                        {"demod", s.rawDemod == "follow" ? s.demod : std::string("classic")} };
        j["rawDemod"] = s.rawDemod;
        // v2.3.0: the local raw-signal tap (/sdr/iq, loopback only)
        j["iqTap"] = { {"clients", nIqSubs.load()}, {"max", IQ_MAX} };
        // v2.3.0: the audio chain, and while Clean is chosen, its carrier lock
        j["demod"] = s.demod;
        j["cleanOptions"] = s.cleanOptions;
        // v2.3.2: always present, so its presence tells a dashboard the engine marks real choices (the Audio
        // switch waits for it: a pick saved by 2.3.0/2.3.1 has no marker and 2.3.2 would move it to Clean)
        j["demodSet"] = s.demodSet;
        if (s.demod == "clean") {
            json off = nullptr;
            if (cleanHasA.load()) off = std::round(cleanOffA.load() * 10.0f) / 10.0f;
            j["clean"] = { {"locked", cleanLockedA.load()}, {"offsetHz", off} };
        }
        return j.dump();
    }

    // -------- zero-sample-flow counters --------
    // Same design as the bridge: producers bump atomics, the control thread
    // samples them into per-second rates. In the daemon these mostly serve the
    // tab's stall banner + external watchdog during transition — the primary
    // self-heal is now "device lost => daemon exits => systemd restarts".
    std::atomic<uint64_t> fftFrameAccum{0};
    std::atomic<uint64_t> audioSampleAccum{0};
    std::atomic<int> fftFpsVal{0};
    std::atomic<int> audioSpsVal{0};
    std::chrono::steady_clock::time_point flowSampleTime = std::chrono::steady_clock::now();
    double zeroFlowSecs = 0.0;   // control thread only
    static constexpr double DEAF_EXIT_S = 10.0;   // v2.1.5: playing with no samples this long = exit
    bool flowWarned = false;     // control thread only

    void sampleFlow(StatusSnapshot& s) { // called from refreshStatus (control thread)
        auto now = std::chrono::steady_clock::now();
        double dt = std::chrono::duration<double>(now - flowSampleTime).count();
        if (dt >= 1.0) {
            uint64_t ff = fftFrameAccum.exchange(0, std::memory_order_relaxed);
            uint64_t as = audioSampleAccum.exchange(0, std::memory_order_relaxed);
            fftFpsVal.store((int)llround((double)ff / dt), std::memory_order_relaxed);
            audioSpsVal.store((int)llround((double)as / dt), std::memory_order_relaxed);
            flowSampleTime = now;
            if (s.playing && ff == 0 && as == 0) {
                zeroFlowSecs += std::min(dt, 2.0);   // one long gap between ticks is not 10 s of evidence
                if (zeroFlowSecs > 5.0 && !flowWarned) {
                    logW("playing but zero FFT/audio flow for %ds - source stalled (USB dongle dropped?)", (int)zeroFlowSecs);
                    flowWarned = true;
                }
                // v2.1.5 (audit item 4): the unit file promises "up but deaf cannot exist", and
                // until now a hung USB transfer only got the warning above - the engine sat there
                // answering /sdr/status while nobody heard anything. Give it DEAF_EXIT_S, then
                // exit nonzero so Restart=always reopens the dongle. Only while playing: a stopped
                // radio has no samples by design.
                if (zeroFlowSecs >= DEAF_EXIT_S) {
                    logE("playing but no samples for %ds - exiting so systemd restarts the radio", (int)zeroFlowSecs);
                    fflush(stdout);
                    _exit(3);
                }
            } else {
                if (flowWarned && (ff || as)) {
                    logI("sample flow recovered (%d fft fps, %d audio sps)",
                         fftFpsVal.load(std::memory_order_relaxed), audioSpsVal.load(std::memory_order_relaxed));
                }
                zeroFlowSecs = 0.0;
                flowWarned = false; // rearm
            }
        }
        s.fftFps = fftFpsVal.load(std::memory_order_relaxed);
        s.audioSps = audioSpsVal.load(std::memory_order_relaxed);
    }

    // ============================ server ============================
    // Ported verbatim from pilnk_bridge @ 5aefe59, audit fixes intact.
    std::atomic<bool> running{false};
    // M1 (audit 2026-07-09): bound concurrent connections so a flood can't
    // exhaust the thread-per-conn model. 64 is generous for a LAN node
    // (dashboard uses 2 WS + short-lived status polls).
    std::atomic<int> activeConns{0};
    // #530: every open connection socket, so exit can wake a handler blocked in recv().
    // A handler erases its fd (under connMtx) BEFORE closing it, so any fd in the set is
    // still open and owned: shutting it down can never hit a reused fd number.
    std::mutex connMtx;
    std::set<int> connFds;
    void closeConn(int fd) {
        { std::lock_guard<std::mutex> lk(connMtx); connFds.erase(fd); }
        close(fd);
    }
    static const int MAX_CONNS = 64;
    int listenFd = -1;
    std::thread acceptThread;

    std::mutex subsMtx;
    std::vector<int> fftSubs;
    std::vector<int> audioSubs;

    // -------- denoised listeners (v2.1.0, see dfn:: above) --------
    // The DSP thread only COPIES each 512-sample chunk into a per-listener queue;
    // the filtering (about 1.4 ms per 10 ms frame on a Pi 5) runs on that listener's
    // own worker thread and is written to its socket there. A slow filter or a slow
    // browser can therefore never stall the raw stream that STT and capsules read.
    struct DnClient {
        int fd = -1;
        std::mutex wmx;                         // one writer at a time: filtered frames vs pongs
        std::mutex qmx;
        std::condition_variable qcv;
        std::deque<std::vector<float>> q;
        std::atomic<bool> dead{false};
        std::thread worker;
        // handleWS joins the worker before letting go; this only matters at process
        // exit, where a still-joinable std::thread would otherwise call std::terminate.
        ~DnClient() { if (worker.joinable()) worker.detach(); }
    };
    static constexpr int    DN_MAX  = 2;        // ~14% of a Pi 5 core each; STT runs alongside
    static constexpr size_t DN_QMAX = 48;       // ~0.5 s: a listener further behind loses the oldest
    std::mutex dnMtx;
    std::vector<std::shared_ptr<DnClient>> dnSubs;
    std::atomic<int> nDnSubs{0};

    void feedDenoise(const float* s, size_t n) {       // DSP thread
        std::lock_guard<std::mutex> lk(dnMtx);
        for (auto& c : dnSubs) {
            if (c->dead.load()) continue;
            { std::lock_guard<std::mutex> ql(c->qmx);
              if (c->q.size() >= DN_QMAX) c->q.pop_front();
              c->q.emplace_back(s, s + n); }
            c->qcv.notify_one();
        }
    }

    static size_t wsHeader(uint8_t hdr[10], size_t len) {   // server->client binary frame, unmasked
        hdr[0] = 0x82;
        if (len < 126) { hdr[1] = (uint8_t)len; return 2; }
        if (len <= 0xFFFF) { hdr[1] = 126; hdr[2] = (len >> 8) & 0xFF; hdr[3] = len & 0xFF; return 4; }
        hdr[1] = 127; for (int i = 0; i < 8; i++) hdr[2+i] = (len >> (8 * (7 - i))) & 0xFF; return 10;
    }

    void dnWorker(std::shared_ptr<DnClient> c) {
        void* st = dfn::api.create(dfn::api.model.c_str(), dfn::ATTEN_LIM_DB, "error");
        if (!st) {
            logW("denoise: could not build a filter for a listener - closing it");
            c->dead = true; shutdown(c->fd, SHUT_RDWR); return;
        }
        const size_t fl = dfn::api.frameLen(st);           // 480 = 10 ms @ 48 kHz for DFN3
        std::vector<float> in(fl), out(fl), pend, outBuf;
        auto lastDrain = std::chrono::steady_clock::now();
        while (!c->dead.load() && running) {
            std::vector<float> chunk;
            {
                std::unique_lock<std::mutex> lk(c->qmx);
                c->qcv.wait_for(lk, std::chrono::milliseconds(250),
                                [&]{ return !c->q.empty() || c->dead.load(); });
                if (c->q.empty()) continue;
                chunk.swap(c->q.front()); c->q.pop_front();
            }
            // The engine packs 512-sample chunks, DFN wants 480-sample frames: re-frame.
            pend.insert(pend.end(), chunk.begin(), chunk.end());
            size_t off = 0;
            while (pend.size() - off >= fl) {
                std::memcpy(in.data(), pend.data() + off, fl * sizeof(float));
                dfn::api.process(st, in.data(), out.data());
                outBuf.insert(outBuf.end(), out.begin(), out.end());
                off += fl;
            }
            if (off) pend.erase(pend.begin(), pend.begin() + off);
            if (!outBuf.empty()) {
                uint8_t hdr[10]; size_t len = outBuf.size() * sizeof(float);
                size_t hl = wsHeader(hdr, len);
                std::lock_guard<std::mutex> wl(c->wmx);
                if (!sendAll(c->fd, hdr, hl) || !sendAll(c->fd, outBuf.data(), len)) { c->dead = true; break; }
                outBuf.clear();
            }
            // "error"-level log lines queue inside the library until read: drain them.
            auto now = std::chrono::steady_clock::now();
            if (dfn::api.nextLog && dfn::api.freeLog && now - lastDrain > std::chrono::seconds(10)) {
                for (char* m; (m = dfn::api.nextLog(st)) != nullptr; ) { logW("denoise: %s", m); dfn::api.freeLog(m); }
                lastDrain = now;
            }
        }
        dfn::api.destroy(st);
        shutdown(c->fd, SHUT_RDWR);   // wakes handleWS's recv so it tidies up and closes the fd
    }

    bool startServer() {
        listenFd = socket(AF_INET, SOCK_STREAM, 0);
        if (listenFd < 0) { logE("socket() failed"); return false; }
        int one = 1;
        setsockopt(listenFd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
        sockaddr_in addr{};
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = INADDR_ANY;
        addr.sin_port = htons(cfg.port);
        if (bind(listenFd, (sockaddr*)&addr, sizeof(addr)) < 0) {
            logE("bind(:%d) failed: %s — is sdrpp/pilnk_bridge still running?", cfg.port, strerror(errno));
            close(listenFd); listenFd = -1; return false;
        }
        if (listen(listenFd, 8) < 0) {
            logE("listen() failed");
            close(listenFd); listenFd = -1; return false;
        }
        running = true;
        acceptThread = std::thread(&PilnkRadioDaemon::acceptLoop, this, listenFd);   // #530: its own copy
        logI("HTTP/WS server listening on 0.0.0.0:%d", cfg.port);
        return true;
    }

    void stopServer() {
        running = false;
        // #530: wake accept(), wait for the thread, THEN close. Closing first raced the
        // accept thread's read of listenFd, and the fd number could be reused under it.
        const int lfd = listenFd;
        if (lfd >= 0) shutdown(lfd, SHUT_RDWR);
        if (acceptThread.joinable()) acceptThread.join();
        if (lfd >= 0) { close(lfd); listenFd = -1; }
        {
            std::lock_guard<std::mutex> lk(subsMtx);
            // #530: shutdown, not close. close() does not wake a recv() blocked in the owning
            // connection thread, and that thread closes the fd itself (closing here too was a double close).
            for (int fd : fftSubs) shutdown(fd, SHUT_RDWR);
            for (int fd : audioSubs) shutdown(fd, SHUT_RDWR);
            fftSubs.clear(); audioSubs.clear();
            dropRawSubs("engine stopping", false);
            // denoised listeners close themselves: flag them, wake them, unblock their sockets
            std::lock_guard<std::mutex> dl(dnMtx);
            for (auto& c : dnSubs) { c->dead = true; c->qcv.notify_all(); shutdown(c->fd, SHUT_RDWR); }
        }
        {   // #530: wake handlers still mid-read (idle preconnect, slow POST): their recv() returns 0
            std::lock_guard<std::mutex> lk(connMtx);
            for (int fd : connFds) shutdown(fd, SHUT_RDWR);
        }
        // #530: connection threads are detached. Wait (bounded) for them to leave before
        // the daemon is destroyed, or a late status reply reads freed members at exit.
        for (int i = 0; i < 300 && activeConns.load(std::memory_order_acquire) > 0; ++i)
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        if (int left = activeConns.load(std::memory_order_acquire); left > 0)
            logW("exit: %d connection(s) still open after 3s", left);
    }

    void acceptLoop(int lfd) {
        while (running) {
            int fd = accept(lfd, NULL, NULL);
            if (fd < 0) { if (running) continue; else break; }
            if (activeConns.load(std::memory_order_relaxed) >= MAX_CONNS) {
                close(fd);   // M1: too many connections — shed load
                continue;
            }
            activeConns.fetch_add(1, std::memory_order_relaxed);
            { std::lock_guard<std::mutex> lk(connMtx); connFds.insert(fd); }   // #530
            std::thread(&PilnkRadioDaemon::handleConn, this, fd).detach();
        }
    }

    static bool sendAll(int fd, const void* buf, size_t len) {
        const uint8_t* p = (const uint8_t*)buf; size_t sent = 0;
        while (sent < len) {
            ssize_t n = send(fd, p + sent, len - sent, MSG_NOSIGNAL);
            if (n <= 0) return false;
            sent += n;
        }
        return true;
    }

    // 2.1.4: one whole WS frame now, or nothing. Never waits: callers hold subsMtx on the
    // radio thread, and a browser that stops reading (background tab, dead Wi-Fi) used to
    // cost 250 ms per send there (SO_SNDTIMEO) - long enough to lose IQ and close the raw
    // tap. A short send can't be resumed (the next frame would land mid-frame), so any
    // shortfall means the caller drops this listener; it reconnects.
    static bool sendFrameNow(int fd, const uint8_t* hdr, size_t hl, const void* data, size_t len) {
        struct iovec iov[2] = { { (void*)hdr, hl }, { const_cast<void*>(data), len } };
        struct msghdr mh{};
        mh.msg_iov = iov; mh.msg_iovlen = len ? 2 : 1;
        ssize_t n;
        do { n = sendmsg(fd, &mh, MSG_DONTWAIT | MSG_NOSIGNAL); } while (n < 0 && errno == EINTR);
        return n == (ssize_t)(hl + len);
    }

    void httpResponse(int fd, const char* status, const char* ctype, const std::string& body) {
        char hdr[512];
        int n = snprintf(hdr, sizeof(hdr),
            "HTTP/1.1 %s\r\n"
            "Content-Type: %s\r\n"
            "Content-Length: %zu\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
            "Access-Control-Allow-Headers: Content-Type\r\n"
            "Connection: close\r\n\r\n",
            status, ctype, body.size());
        sendAll(fd, hdr, n);
        if (!body.empty()) sendAll(fd, body.data(), body.size());
    }

    // header lookup (case-insensitive) in a raw request string
    static std::string header(const std::string& req, const std::string& key) {
        std::string lk = key; for (auto& ch : lk) ch = tolower(ch);
        size_t pos = 0;
        while (true) {
            size_t eol = req.find("\r\n", pos);
            if (eol == std::string::npos) break;
            std::string line = req.substr(pos, eol - pos);
            size_t colon = line.find(':');
            if (colon != std::string::npos) {
                std::string hk = line.substr(0, colon);
                for (auto& ch : hk) ch = tolower(ch);
                if (hk == lk) {
                    std::string v = line.substr(colon + 1);
                    size_t s = v.find_first_not_of(" \t");
                    return s == std::string::npos ? "" : v.substr(s);
                }
            }
            pos = eol + 2;
        }
        return "";
    }

    // -------- Origin / token gate (audit M3, 2026-07-09) --------
    // A no-cors POST from ANY website the operator visits (or DNS rebinding)
    // could otherwise flip playing:true. Rules:
    //  - no Origin header (curl, watchdog, scripts) => allowed
    //  - loopback origins (host EXACTLY localhost / 127.0.0.1 / [::1]) => allowed
    //  - otherwise the origin must be in config allowedOrigins (the fleet
    //    installer sets this to the node's dashboard origin)
    // Token (optional, config "token"): required on POST via X-PiLNK-Token.

    // ":digits" (1-5 digits) — the port part of an Origin, if there is one.
    static bool validPort(const std::string& s) {
        if (s.size() < 2 || s.size() > 6 || s[0] != ':') return false;
        for (size_t i = 1; i < s.size(); ++i) if (!isdigit((unsigned char)s[i])) return false;
        return true;
    }

    // True only when an Origin names this machine by a loopback name: http or
    // https, host EXACTLY localhost / 127.0.0.1 / [::1], any port or none.
    // 27 Sep 2026 (node security review M3): this used to be a prefix match, so
    // "http://localhost.evil.example" and "http://127.0.0.1.evil.example" (real
    // hostnames anyone can register) counted as localhost and got straight in.
    // Fixed in engine 2.1.1.
    static bool isLoopbackOrigin(std::string origin) {
        while (!origin.empty() && (origin.back() == ' ' || origin.back() == '\t')) origin.pop_back();
        std::string host;
        if (origin.rfind("http://", 0) == 0) host = origin.substr(7);
        else if (origin.rfind("https://", 0) == 0) host = origin.substr(8);
        else return false;
        std::string port;
        if (!host.empty() && host[0] == '[') {                  // IPv6 literal
            size_t rb = host.find(']');
            if (rb == std::string::npos) return false;
            port = host.substr(rb + 1);
            host = host.substr(0, rb + 1);
        } else {
            size_t colon = host.find(':');
            if (colon != std::string::npos) { port = host.substr(colon); host = host.substr(0, colon); }
        }
        if (!port.empty() && !validPort(port)) return false;
        for (auto& ch : host) ch = tolower((unsigned char)ch);
        return host == "localhost" || host == "127.0.0.1" || host == "[::1]";
    }

    bool originAllowed(const std::string& req) {
        std::string origin = header(req, "Origin");
        if (origin.empty()) return true;
        if (isLoopbackOrigin(origin)) return true;
        for (auto& a : cfg.allowedOrigins) if (origin == a) return true;
        logW("origin rejected: %s", origin.c_str());
        return false;
    }

    void handleConn(int fd) {
        // M1: RAII — decrement the active-connection count on EVERY exit path
        // (early returns, WS lifetime, errors). acceptLoop already incremented.
        struct ConnGuard { std::atomic<int>& c; ~ConnGuard() { c.fetch_sub(1, std::memory_order_release); } } _cg{activeConns};   // #530: release pairs with stopServer's acquire
        int one = 1; setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
        // M1: recv timeout bounds slowloris (client that connects and dribbles
        // or never completes its request headers). 15s is ample for a real
        // request; the WS keep-alive loop below tolerates this timeout so idle
        // subscribers are NOT dropped.
        struct timeval rcvto{15, 0};
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &rcvto, sizeof(rcvto));
        // read request headers
        std::string req;
        char buf[2048];
        while (req.find("\r\n\r\n") == std::string::npos) {
            ssize_t n = recv(fd, buf, sizeof(buf), 0);
            if (n <= 0) { closeConn(fd); return; }
            req.append(buf, n);
            if (req.size() > 65536) { closeConn(fd); return; }
        }
        // parse request line
        size_t sp1 = req.find(' ');
        size_t sp2 = req.find(' ', sp1 + 1);
        if (sp1 == std::string::npos || sp2 == std::string::npos) { closeConn(fd); return; }
        std::string method = req.substr(0, sp1);
        std::string path = req.substr(sp1 + 1, sp2 - sp1 - 1);

        // Origin gate (audit M3) — applies to WS upgrades and POSTs alike
        if (!originAllowed(req)) {
            httpResponse(fd, "403 Forbidden", "application/json", "{\"ok\":false,\"error\":\"origin not allowed\"}");
            closeConn(fd); return;
        }

        // WebSocket upgrade?
        std::string upg = header(req, "Upgrade");
        for (auto& ch : upg) ch = tolower(ch);
        if (upg == "websocket") { handleWS(fd, req, path); return; }

        if (method == "OPTIONS") { httpResponse(fd, "204 No Content", "text/plain", ""); closeConn(fd); return; }

        // token gate (audit M3, optional) — control writes only
        if (method == "POST" && !cfg.token.empty() && header(req, "X-PiLNK-Token") != cfg.token) {
            httpResponse(fd, "401 Unauthorized", "application/json", "{\"ok\":false,\"error\":\"bad token\"}");
            closeConn(fd); return;
        }

        // read body if present
        std::string body;
        size_t hdrEnd = req.find("\r\n\r\n") + 4;
        body = req.substr(hdrEnd);
        int clen = 0;
        try { clen = std::stoi(header(req, "Content-Length")); } catch (...) { clen = 0; }
        // M2 (audit 2026-07-09): cap the body. Control JSON is tiny; a request
        // advertising a huge Content-Length would otherwise grow `body`
        // unbounded (memory-exhaustion DoS). Reject anything over 64 KB.
        if (clen < 0) clen = 0;
        if (clen > 65536) {
            httpResponse(fd, "413 Payload Too Large", "application/json", "{\"ok\":false,\"error\":\"body too large\"}");
            closeConn(fd); return;
        }
        while ((int)body.size() < clen) {
            ssize_t n = recv(fd, buf, sizeof(buf), 0);
            if (n <= 0) break;
            body.append(buf, n);
        }

        // v2.1.5: belt and braces. Whatever one request throws, it gets a 400 - never std::terminate.
        try {
            routeHttp(fd, method, path, body);
        } catch (const std::exception& ex) {
            logW("http: %s %s refused: %s", method.c_str(), path.c_str(), ex.what());
            httpResponse(fd, "400 Bad Request", "application/json", "{\"ok\":false,\"error\":\"bad request\"}");
        }
        closeConn(fd);
    }

    // "" = valid, and `out` holds the commands to queue; otherwise the reason, and nothing queued.
    std::string validateControl(const std::string& path, const json& b, std::vector<Command>& out) {
        if (!b.is_object()) return "body must be a JSON object";
        auto num = [&](const char* k, double lo, double hi, double& v) -> std::string {
            const json& x = b.at(k);
            if (!x.is_number()) return std::string(k) + " must be a number";
            v = x.get<double>();
            if (!std::isfinite(v) || v < lo || v > hi) return std::string(k) + " out of range";
            return "";
        };
        auto flag = [&](const char* k, bool& v) -> std::string {
            const json& x = b.at(k);
            if (!x.is_boolean()) return std::string(k) + " must be true or false";
            v = x.get<bool>(); return "";
        };
        Command c; std::string e;
        if (path == "/sdr/frequency" && b.contains("hz")) {
            c.type = Command::FREQ;
            if (!(e = num("hz", VFO_MIN_HZ, VFO_MAX_HZ, c.dval)).empty()) return e;
            out.push_back(c);
        } else if (path == "/sdr/mode" && b.contains("mode")) {
            if (!b["mode"].is_string()) return "mode must be a string";
            std::string ms = b["mode"].get<std::string>();
            int m = modeFromString(ms);
            if (m < 0) return modeKnownButUnsupported(ms) ? "mode not supported (v2 is AM-only)" : "bad request";
            c.type = Command::MODE; c.ival = m; out.push_back(c);
        } else if (path == "/sdr/bandwidth" && b.contains("hz")) {
            c.type = Command::BANDWIDTH;
            if (!(e = num("hz", BW_MIN_HZ, BW_MAX_HZ, c.dval)).empty()) return e;
            out.push_back(c);
        } else if (path == "/sdr/playing" && b.contains("on")) {
            c.type = Command::PLAYING;
            if (!(e = flag("on", c.bval)).empty()) return e;
            out.push_back(c);
        } else if (path == "/sdr/squelch" && (b.contains("enabled") || b.contains("level") || b.contains("auto") || b.contains("margin"))) {
            if (b.contains("enabled")) {
                Command sm; sm.type = Command::SQUELCH_MODE;
                if (!(e = flag("enabled", sm.bval)).empty()) return e;
                out.push_back(sm);
            }
            if (b.contains("level")) {
                Command sl; sl.type = Command::SQUELCH_LEVEL;
                if (!(e = num("level", SQ_MIN_DB, SQ_MAX_DB, sl.dval)).empty()) return e;
                out.push_back(sl);
            }
            if (b.contains("auto")) {
                Command sa; sa.type = Command::SQUELCH_AUTO;
                if (!(e = flag("auto", sa.bval)).empty()) return e;
                out.push_back(sa);
            }
            if (b.contains("margin")) {
                Command smg; smg.type = Command::SQUELCH_MARGIN;
                if (!(e = num("margin", SQ_MARGIN_MIN, SQ_MARGIN_MAX, smg.dval)).empty()) return e;
                out.push_back(smg);
            }
        } else if (path == "/sdr/gain" && b.contains("index")) {
            if (!b["index"].is_number_integer()) return "index must be a whole number";
            long long ix = b["index"].get<long long>();
            size_t steps; { std::lock_guard<std::mutex> lk(statusMtx); steps = status.rfGainSteps.size(); }
            long long maxIx = steps ? (long long)steps - 1 : 63;     // no tuner yet: any plausible index
            if (ix < 0 || ix > maxIx) return "index out of range";
            c.type = Command::GAIN_INDEX; c.ival = (int)ix; out.push_back(c);
        } else if (path == "/sdr/demod" && (b.contains("demod") || b.contains("options") || b.contains("raw"))) {
            // v2.3.0: {"demod":"classic"|"clean"} and/or {"options":"<CleanOptions>"}, whole or not at all
            // v2.3.1: and/or {"raw":"classic"|"follow"}: what /sdr/audio_raw carries
            std::vector<Command> two;
            if (b.contains("demod")) {
                const json& x = b["demod"];
                if (!x.is_string() || (x.get<std::string>() != "classic" && x.get<std::string>() != "clean"))
                    return "demod must be classic or clean";
                Command d; d.type = Command::DEMOD; d.sval = x.get<std::string>(); two.push_back(d);
            }
            if (b.contains("options")) {
                const json& x = b["options"];
                if (!x.is_string()) return "options must be a string";
                pdsp::CleanOptions o; std::string why;
                if (!pdsp::CleanOptions::parse(x.get<std::string>(), o, why)) return "options: " + why;
                Command d; d.type = Command::CLEAN_OPTIONS; d.sval = o.str(); two.push_back(d);
            }
            if (b.contains("raw")) {
                const json& x = b["raw"];
                if (!x.is_string() || (x.get<std::string>() != "classic" && x.get<std::string>() != "follow"))
                    return "raw must be classic or follow";
                Command d; d.type = Command::RAW_DEMOD; d.sval = x.get<std::string>(); two.push_back(d);
            }
            for (auto& d : two) out.push_back(d);
        } else if (path == "/sdr/agc" && b.contains("on")) {
            c.type = Command::AGC;
            if (!(e = flag("on", c.bval)).empty()) return e;
            out.push_back(c);
        } else {
            return "bad request";
        }
        return "";
    }

    void routeHttp(int fd, const std::string& method, const std::string& path, const std::string& body) {
        if (method == "GET" && path == "/sdr/status") {
            httpResponse(fd, "200 OK", "application/json", statusJson());
            return;
        }
        if (method == "POST") {
            // v2.1.5 (STT audit items 1 + 3). Every field is type- and range-checked BEFORE
            // anything is queued, so a request is applied whole or not at all. Before this, a
            // wrong type ({"hz":"x"}, {"on":1}, {"level":null}) reached .get<>() outside any try,
            // nlohmann threw type_error.302 and the whole engine aborted - no login needed - and
            // an absurd value ({"hz":1e30}) was accepted, saved and survived restarts.
            json b;
            try { b = json::parse(body); } catch (...) {
                httpResponse(fd, "400 Bad Request", "application/json", "{\"ok\":false,\"error\":\"bad json\"}");
                return;
            }
            std::vector<Command> cmds;
            std::string err = validateControl(path, b, cmds);
            if (err.empty()) enqueueAll(cmds);
            httpResponse(fd, err.empty() ? "200 OK" : "400 Bad Request", "application/json",
                         err.empty() ? "{\"ok\":true}" : std::string("{\"ok\":false,\"error\":\"") + err + "\"}");
            return;
        }
        httpResponse(fd, "404 Not Found", "application/json", "{\"ok\":false,\"error\":\"not found\"}");
    }

    // -------- WebSocket --------
    // v2.1.3: is the TCP peer this machine? (the listener is AF_INET, 0.0.0.0)
    static bool peerIsLoopback(int fd) {
        sockaddr_storage ss{}; socklen_t sl = sizeof(ss);
        if (getpeername(fd, (sockaddr*)&ss, &sl) != 0) return false;
        if (ss.ss_family == AF_INET)
            return (ntohl(((sockaddr_in*)&ss)->sin_addr.s_addr) >> 24) == 127;
        if (ss.ss_family == AF_INET6) {
            const in6_addr& a = ((sockaddr_in6*)&ss)->sin6_addr;
            if (IN6_IS_ADDR_LOOPBACK(&a)) return true;
            return IN6_IS_ADDR_V4MAPPED(&a) && a.s6_addr[12] == 127;
        }
        return false;
    }

    // v2.1.3: why a raw-tap request is refused ("" = allowed). Node-local only: a reader
    // on this machine, not a web page, not something forwarded from elsewhere.
    // v2.3.0: the IQ tap (iq = true) has the same rules, its own readers and its own limit.
    std::string rawRefusal(int fd, const std::string& req, bool iq = false) {
        std::string origin = header(req, "Origin");
        if (!peerIsLoopback(fd)) return "403";
        if (!origin.empty() && !isLoopbackOrigin(origin)) return "403";
        for (const char* h : {"X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded", "Via"})
            if (!header(req, h).empty()) return "403";
        if (iq) {
            std::lock_guard<std::mutex> lk(iqMtx);
            if (!iqAccepting) return "503 radio stopped";
            if ((int)iqSubs.size() >= IQ_MAX) return "503 iq tap full";
            return "";
        }
        std::lock_guard<std::mutex> lk(rawMtx);
        if (!rawAccepting) return "503 radio stopped";
        if ((int)rawSubs.size() >= RAW_MAX) return "503 raw tap full";
        return "";
    }

    void handleWS(int fd, const std::string& req, const std::string& path) {
        std::string key = header(req, "Sec-WebSocket-Key");
        if (key.empty()) { closeConn(fd); return; }
        const bool rawAsked = path.substr(0, path.find('?')) == "/sdr/audio_raw";
        const bool iqAsked = path.substr(0, path.find('?')) == "/sdr/iq";   // v2.3.0
        if (rawAsked || iqAsked) {
            std::string why = rawRefusal(fd, req, iqAsked);
            if (why == "403") {
                logW("%s tap: refused a reader that is not local", iqAsked ? "iq" : "raw");
                httpResponse(fd, "403 Forbidden", "application/json", "{\"ok\":false,\"error\":\"local only\"}");
                closeConn(fd); return;
            }
            if (!why.empty()) {
                httpResponse(fd, "503 Service Unavailable", "application/json",
                             "{\"ok\":false,\"error\":\"" + why.substr(4) + "\"}");
                closeConn(fd); return;
            }
        }
        std::string accept = pilnk::wsAccept(key);
        std::string resp =
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: " + accept + "\r\n\r\n";
        if (!sendAll(fd, resp.data(), resp.size())) { closeConn(fd); return; }

        // v2.1.0: split off a query string, so /sdr/audio?denoise=1 is still /sdr/audio.
        std::string base = path, query;
        size_t qpos = path.find('?');
        if (qpos != std::string::npos) { base = path.substr(0, qpos); query = path.substr(qpos + 1); }
        std::vector<int>* subs = nullptr;
        std::shared_ptr<DnClient> dn;
        bool dnAsked = false;
        if (base == "/sdr/fft") subs = &fftSubs;
        else if (base == "/sdr/audio") {
            dnAsked = ("&" + query + "&").find("&denoise=1&") != std::string::npos;
            if (dnAsked && dfn::api.ok) {
                std::lock_guard<std::mutex> lk(dnMtx);
                if ((int)dnSubs.size() < DN_MAX) {
                    dn = std::make_shared<DnClient>();
                    dn->fd = fd;
                    dnSubs.push_back(dn);
                    nDnSubs.store((int)dnSubs.size());
                }
            }
            if (!dn) subs = &audioSubs;   // not asked, not available, or full: plain audio (fail-soft)
        }
        else if (base != "/sdr/audio_raw" && base != "/sdr/iq") { closeConn(fd); return; }

        // 2.1.4: broadcast() and plain-listener pongs no longer wait at all (sendFrameNow);
        // this timeout now bounds the denoise/raw workers' own sends and the handshake.
        // H2 fix (audit 2026-07-09): bound the send. broadcast() runs on the
        // producer (DSP/IQ) threads and drops any subscriber whose sendAll()
        // fails. Without a send timeout, a stuck/paused client (socket buffer
        // full, tab backgrounded, malicious hold) blocks that send forever,
        // stalling audio for EVERY listener and blocking sub/unsub on subsMtx.
        // SO_SNDTIMEO makes the send fail fast so the existing drop logic
        // evicts the laggard. A healthy LAN browser drains continuously and
        // never hits this; ~250ms caps the worst-case producer stall from one
        // bad client before eviction.
        struct timeval sndto{0, 250000};
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &sndto, sizeof(sndto));
        std::shared_ptr<RawClient> raw;
        if (rawAsked) {
            int sb = RAW_SNDBUF;
            setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &sb, sizeof(sb));
            raw = std::make_shared<RawClient>();
            raw->fd = fd;
            std::lock_guard<std::mutex> lk(rawMtx);   // re-check: the radio may have stopped meanwhile
            if (!rawAccepting || (int)rawSubs.size() >= RAW_MAX) { closeConn(fd); return; }
            raw->worker = std::thread(&PilnkRadioDaemon::rawWorker, this, raw);
            rawSubs.push_back(raw);
            nRawSubs.store((int)rawSubs.size());
            logI("WS client subscribed to %s (unsquelched, local, %d of %d)", base.c_str(), (int)rawSubs.size(), RAW_MAX);
        } else if (iqAsked) {     // v2.3.0: same client type and writer as the raw tap
            int sb = IQ_SNDBUF;
            setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &sb, sizeof(sb));
            raw = std::make_shared<RawClient>();
            raw->fd = fd;
            std::lock_guard<std::mutex> lk(iqMtx);    // re-check: the radio may have stopped meanwhile
            if (!iqAccepting || (int)iqSubs.size() >= IQ_MAX) { closeConn(fd); return; }
            raw->worker = std::thread(&PilnkRadioDaemon::rawWorker, this, raw);
            iqSubs.push_back(raw);
            nIqSubs.store((int)iqSubs.size());
            logI("WS client subscribed to %s (raw signal, local, %d of %d)", base.c_str(), (int)iqSubs.size(), IQ_MAX);
        } else if (dn) {
            dn->worker = std::thread(&PilnkRadioDaemon::dnWorker, this, dn);
            logI("WS client subscribed to %s (denoised, %d of %d)", base.c_str(), nDnSubs.load(), DN_MAX);
        } else {
            { std::lock_guard<std::mutex> lk(subsMtx); subs->push_back(fd); refreshSubCounts(); }
            if (dnAsked) logI("WS client subscribed to %s (asked for denoise: %s - plain audio instead)",
                              base.c_str(), dfn::api.ok ? "all denoise slots in use" : dfn::api.why.c_str());
            else         logI("WS client subscribed to %s", base.c_str());
        }
        // Pongs must not interleave with data frames on the same socket. Plain listeners
        // share subsMtx with broadcast(); a denoised listener's writer is its own worker.
        std::mutex& wmx = raw ? raw->wmx : dn ? dn->wmx : subsMtx;

        // keep alive: parse client frames properly (audit L2) — PONG the
        // PINGs so protocol-correct non-browser clients don't drop us, unmask
        // payloads, honor close. Idle timeouts (M1 SO_RCVTIMEO) at a frame
        // boundary are normal; a client stalled MID-frame gets 3 strikes.
        auto recvExact = [&](uint8_t* buf, size_t need, bool atFrameStart) -> int {
            size_t got = 0; int idleStrikes = 0;
            while (got < need && running) {
                ssize_t n = recv(fd, buf + got, need - got, 0);
                if (n > 0) { got += n; idleStrikes = 0; continue; }
                if (n == 0) return -1; // peer closed
                if (errno == EINTR) continue;   // 2.1.4: a stop/continue (or any signal) is not a hang-up
                if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    if (atFrameStart && got == 0) continue;   // idle subscriber: fine forever
                    if (++idleStrikes >= 3) return -1;        // stalled mid-frame: drop
                    continue;
                }
                return -1;
            }
            return running ? (int)got : -1;
        };
        while (running) {
            uint8_t h[2];
            if (recvExact(h, 2, true) < 0) break;
            uint8_t op = h[0] & 0x0F;
            bool masked = h[1] & 0x80;
            uint64_t plen = h[1] & 0x7F;
            if (plen == 126) {
                uint8_t ext[2]; if (recvExact(ext, 2, false) < 0) break;
                plen = ((uint64_t)ext[0] << 8) | ext[1];
            } else if (plen == 127) {
                uint8_t ext[8]; if (recvExact(ext, 8, false) < 0) break;
                plen = 0; for (int i = 0; i < 8; i++) plen = (plen << 8) | ext[i];
            }
            if (plen > 4096) break; // control/client frames are tiny; oversized = protocol abuse
            uint8_t mask[4] = {0,0,0,0};
            if (masked && recvExact(mask, 4, false) < 0) break;
            std::vector<uint8_t> pay(plen);
            if (plen && recvExact(pay.data(), plen, false) < 0) break;
            if (masked) for (size_t i = 0; i < plen; i++) pay[i] ^= mask[i % 4];
            if (op == 0x8) break;         // close
            if (op == 0x9) {              // ping -> pong with same payload
                uint8_t ph[2] = { 0x8A, (uint8_t)plen };
                std::lock_guard<std::mutex> lk(wmx); // serialize with this socket's data writes
                if (!raw && !dn) {                   // plain listener: wmx is subsMtx - never wait under it
                    if (!sendFrameNow(fd, ph, 2, pay.data(), plen)) break;
                } else if (!sendAll(fd, ph, 2) || (plen && !sendAll(fd, pay.data(), plen))) break;
            }
            // 0xA (pong), 0x1/0x2 (client data): ignored
        }
        if (dn) {
            // Stop the worker BEFORE closing: it may be mid-send on this fd, and a
            // closed fd number can be reused by the next connection within microseconds.
            dn->dead = true; dn->qcv.notify_all();
            if (dn->worker.joinable()) dn->worker.join();
            std::lock_guard<std::mutex> lk(dnMtx);
            auto it = std::find(dnSubs.begin(), dnSubs.end(), dn);
            if (it != dnSubs.end()) dnSubs.erase(it);
            nDnSubs.store((int)dnSubs.size());
        } else if (raw) {
            // Stop the writer BEFORE closing (same reason as the denoise worker above).
            raw->dead = true; raw->qcv.notify_all();
            if (raw->worker.joinable()) raw->worker.join();
            if (iqAsked) {
                std::lock_guard<std::mutex> lk(iqMtx);
                auto it = std::find(iqSubs.begin(), iqSubs.end(), raw);
                if (it != iqSubs.end()) iqSubs.erase(it);
                nIqSubs.store((int)iqSubs.size());
            } else {
                std::lock_guard<std::mutex> lk(rawMtx);
                auto it = std::find(rawSubs.begin(), rawSubs.end(), raw);
                if (it != rawSubs.end()) rawSubs.erase(it);
                nRawSubs.store((int)rawSubs.size());
            }
        } else {
            std::lock_guard<std::mutex> lk(subsMtx);
            auto it = std::find(subs->begin(), subs->end(), fd);
            if (it != subs->end()) subs->erase(it);
            refreshSubCounts();
        }
        closeConn(fd);
        logI("WS client left %s%s", base.c_str(), dn ? " (denoised)" : iqAsked ? " (raw signal)" : raw ? " (unsquelched)" : "");
    }

    void broadcast(std::vector<int>& subs, const uint8_t* data, size_t len) {
        // build a single binary frame (server->client, unmasked)
        uint8_t hdr[10]; size_t hl;
        hdr[0] = 0x82; // FIN + binary
        if (len < 126) { hdr[1] = (uint8_t)len; hl = 2; }
        else if (len <= 0xFFFF) { hdr[1] = 126; hdr[2] = (len >> 8) & 0xFF; hdr[3] = len & 0xFF; hl = 4; }
        else { hdr[1] = 127; for (int i = 0; i < 8; i++) hdr[2+i] = (len >> (8 * (7 - i))) & 0xFF; hl = 10; }
        std::lock_guard<std::mutex> lk(subsMtx);
        for (size_t i = 0; i < subs.size();) {
            int fd = subs[i];
            if (!sendFrameNow(fd, hdr, hl, data, len)) {   // 2.1.4: full socket = evict, never wait
                // 2.1.3: shutdown, not close. handleWS still owns this fd and closes it when
                // its recv wakes; closing here too was a double close that could hit an fd
                // number already reused by a new connection.
                shutdown(fd, SHUT_RDWR); subs.erase(subs.begin() + i);
            } else { i++; }
        }
        refreshSubCounts();
    }
};

// ======================= main =======================
static std::atomic<bool> g_stop{false};
static void onSignal(int) { g_stop = true; }

int main(int argc, char** argv) {
    std::string cfgPath = "/etc/pilnkradio/config.json";
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--config" && i + 1 < argc) cfgPath = argv[++i];
        else if (a == "--version") { printf("pilnkradio %s\n", PILNKRADIO_VERSION); return 0; }
        else if (a == "--selftest") {
            std::string dump;
            if (i + 2 < argc && std::string(argv[i + 1]) == "--dump") dump = argv[i + 2];
            else if (i + 1 < argc && std::string(argv[i + 1]) == "--dump") {
                fprintf(stderr, "usage: pilnkradio --selftest [--dump <dir>]\n"); return 2; }
            Config tcfg; tcfg.path = "/dev/null";
            PilnkRadioDaemon d(tcfg);
            return d.selfTest(dump);
        }
        else { fprintf(stderr, "usage: pilnkradio [--config <path>] [--version] [--selftest [--dump <dir>]]\n"); return 2; }
    }

    logI("pilnkradio %s starting (config: %s)", PILNKRADIO_VERSION, cfgPath.c_str());
    Config cfg;
    if (!cfg.load(cfgPath)) {
        logW("config: %s not found — writing defaults", cfgPath.c_str());
        cfg.path = cfgPath;
        cfg.demodSet = true;                             // v2.3.2: a fresh install starts on the default, marked
        cfg.save();
    } else if (cfg.demodMigrated) {
        cfg.save();                                      // v2.3.2: once, so the move to Clean is never repeated
    }
    logI("config: serial=%s vfo=%.0f mode=%s bw=%.0f gainIdx=%d ppm=%d squelch=%s@%.1f playing=%s port=%d",
         cfg.serial.c_str(), cfg.vfoHz, cfg.mode.c_str(), cfg.bandwidthHz, cfg.gainIndex, cfg.ppm,
         cfg.squelchEnabled ? "on" : "off", cfg.squelchLevel, cfg.playing ? "true" : "false", cfg.port);

    // v2.1.0: optional listener denoise. Probed HERE, before any thread exists, because
    // the probe forks — and a crash in a bad library must take down the child, not us.
    dfn::probe();

    signal(SIGINT, onSignal);
    signal(SIGTERM, onSignal);
    signal(SIGPIPE, SIG_IGN);

    PilnkRadioDaemon daemon(cfg);
    if (!daemon.start()) {
        logE("startup failed — exiting nonzero so systemd retries");
        return 1;
    }

    // Self-heal contract: any unrecoverable condition (device lost, port gone)
    // makes this process EXIT NONZERO. systemd Restart=always brings it back;
    // a udev rule restarts it on V4 replug. "Up but deaf" cannot exist.
    while (!g_stop) std::this_thread::sleep_for(std::chrono::milliseconds(200));

    logI("signal received — shutting down");
    daemon.stop();
    logI("bye");
    return 0;
}
