// HarmonyForge v2 - generative band instrument for Akai MPC / Force, by Zganine.
// v2: known 8-bar chord progressions per style (3 per style, chosen by Seed
// or the Progression parameter), voice-led chord voicings, motif melody
// (chord tones on strong steps, passing tones, question/answer, final
// resolution), bass approaches to the next chord, drum fills. The same
// engine exists in midi/harmonyforge_midi.py, which writes .mid files
// (plugins cannot send MIDI to MPC tracks nor write files).
//
// One instrument that plays a whole generated band over an 8-bar loop, locked to the MPC
// transport: a known chord progression, rhythmic chord stabs/pads, a bass line that
// follows the chords, a melody that follows the progression, and synthesized
// drums. 24 styles (pop to hard techno, acid, trance, jazz...) are data tables
// of 16-step patterns + progression + swing, not duplicated code.
//
// Why an instrument and not a MIDI sequencer: MPC plugins cannot send MIDI to
// MPC tracks, so the sequencer makes its own sound (like the SDK's Orbit).
//
// Signal flow:
//   transport position -> 16th-note step clock (swing) -> style patterns
//     -> drums (kick/snare/hats/perc, synthesized)
//     -> bass voice (sine+square, resonant SVF; acid mode = slides/accents)
//     -> chord voices (detuned saws through SVF)
//     -> melody voice (pluck)
//     -> soft limiter -> Volume -> out L/R
//
// Playing it: Play = Transport runs while the MPC plays (locked to song
// position, so loops always land on the same pattern); while stopped, holding
// a pad/key auditions it and transposes (C = no transposition). Play = Always
// free-runs at the host tempo. Change Seed to regenerate the variations.
//
// Realtime: no allocation/locks/IO in process(); fixed voice pools; pattern
// decisions are integer hashes of (seed, bar, step), so a loop is stable.

#include "mpc_plugin.h"
#include "harmony_data.h"  // generated style/progression tables

#include <cmath>
#include <cstdint>

namespace {

// ---------------------------------------------------------------------------
// Parameters (index, id and order are permanent once projects exist)
// ---------------------------------------------------------------------------
enum ParamIndex
{
    kVolume = 0,   // dB (parameter 0: harmless when the host nudges it)
    kStyle,        // 24 styles
    kKey,          // C..B
    kMode,         // Auto (style), Major, Minor, Dorian, Mixolydian
    kComplexity,   // % : chord extensions, bass movement, extra hits
    kDensity,      // % : how many pattern hits actually play
    kSwing,        // % offset added to the style's swing
    kSeed,         // 0..999 : change it to regenerate the variations
    kPlay,         // Transport / Hold Key / Always
    kDrumsOn, kDrumLevel,
    kBassOn,  kBassLevel,
    kChordsOn, kChordLevel,
    kMelodyOn, kMelodyLevel,
    kBrightness,   // % : filter openness
    kChordGate,    // % : chord length multiplier
    kMelodyDens,   // % : melody note probability
    kHumanize,     // % : velocity variation
    kProgression,  // Auto (by Seed) / Prog 1..3 (appended in v2)
    kNumParams
};

constexpr float kPi = 3.14159265358979f;
const char* const kKeyNames[] = { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" };

// Modes: 0 Major, 1 Minor (natural), 2 Dorian, 3 Mixolydian
const int kScales[4][7] = {
    { 0, 2, 4, 5, 7, 9, 11 },
    { 0, 2, 3, 5, 7, 8, 10 },
    { 0, 2, 3, 5, 7, 9, 10 },
    { 0, 2, 4, 5, 7, 9, 10 },
};

// Bass behaviours
enum BassStyle { kBassRoot = 0, kBassRootFifth, kBassOctave, kBassWalking,
                 kBassAcid, kBassOffbeat, kBassSyncopated };

// Style/progression tables are generated from midi/harmonyforge_midi.py
// (single source of truth for plugin + MIDI companion): 24 styles, each
// with 3 known 8-bar progressions. See harmony_data.h.
using hfdata::ChordSpec;
using hfdata::Prog;
using hfdata::Style;
using hfdata::kNumStyles;
using hfdata::kStyles;

// Deterministic hash -> 0..1, stable per (seed, bar, step, salt) so the
// 8-bar loop repeats identically until the seed/style changes.
inline float hash01(uint32_t seed, int bar, int step, int salt)
{
    uint32_t h = seed * 2654435761u + (uint32_t)(bar * 64 + step) * 40503u + (uint32_t)salt * 0x9E3779B9u;
    h ^= h >> 13; h *= 0x5BD1E995u; h ^= h >> 15;
    return (float)(h & 0xFFFFFFu) / 16777216.0f;
}

// ---------------------------------------------------------------------------
// Voices
// ---------------------------------------------------------------------------
struct Voice
{
    bool  active = false;
    int   wave = 0;              // 0 sine, 1 saw, 2 square, 3 triangle
    float phase = 0.0f, phaseInc = 0.0f, targetInc = 0.0f, glideCoef = 0.0f;
    float env = 0.0f, attackRate = 0.0f, decayCoef = 0.0f, sustain = 0.0f, releaseCoef = 0.0f;
    int   gateLeft = 0;          // samples until release
    float gain = 0.0f, panL = 0.7f, panR = 0.7f;
    // state-variable lowpass
    float svfLow = 0.0f, svfBand = 0.0f, svfF = 0.2f, svfQ = 1.4f;
    float cutoffBase = 2000.0f, cutoffEnvAmt = 0.0f;   // acid sweep
    uint32_t age = 0;
};

struct DrumVoice
{
    bool  active = false;
    int   type = 0;              // 0 kick, 1 snare, 2 hat, 3 open hat, 4 perc/clap
    float phase = 0.0f, freq = 100.0f, freqEnd = 50.0f, pitchCoef = 0.0f;
    float env = 0.0f, decayCoef = 0.0f, gain = 0.0f;
    float hpState = 0.0f, prevIn = 0.0f;
    uint32_t noise = 22222u;
};

inline float oscSample(int wave, float phase)
{
    switch (wave)
    {
        case 0:  return std::sin(2.0f * kPi * phase);
        case 1:  return 2.0f * phase - 1.0f;                       // saw
        case 2:  return phase < 0.5f ? 0.8f : -0.8f;               // square
        default: return phase < 0.5f ? (4.0f * phase - 1.0f) : (3.0f - 4.0f * phase);
    }
}

} // namespace

class HarmonyForge : public mpc::Plugin
{
public:
    HarmonyForge() : mpc::Plugin(makeInfo())
    {
        addParam(mpc::floatParam ("volume",     "Volume",     -30.0f, 6.0f, -6.0f, "dB", 1));
        {
            std::vector<std::string> names;
            for (int i = 0; i < kNumStyles; ++i) names.push_back(kStyles[i].name);
            addParam(mpc::choiceParam("style", "Style", names, 5));   // House
        }
        addParam(mpc::choiceParam("key",        "Key",        {"C","C#","D","D#","E","F","F#","G","G#","A","A#","B"}, 9));
        addParam(mpc::choiceParam("mode",       "Mode",       {"Auto","Major","Minor","Dorian","Mixolydian"}, 0));
        addParam(mpc::floatParam ("complexity", "Complexity", 0.0f, 100.0f, 50.0f, "%", 0));
        addParam(mpc::floatParam ("density",    "Density",    0.0f, 100.0f, 70.0f, "%", 0));
        addParam(mpc::floatParam ("swing",      "Swing",      -30.0f, 30.0f, 0.0f, "%", 0));
        addParam(mpc::intParam   ("seed",       "Seed",       0, 999, 42, ""));
        addParam(mpc::choiceParam("play",       "Play",       {"Transport","Hold Key","Always"}, 0));
        addParam(mpc::boolParam  ("drums_on",   "Drums",      true));
        addParam(mpc::floatParam ("drum_level", "Drum Level", 0.0f, 100.0f, 80.0f, "%", 0));
        addParam(mpc::boolParam  ("bass_on",    "Bass",       true));
        addParam(mpc::floatParam ("bass_level", "Bass Level", 0.0f, 100.0f, 80.0f, "%", 0));
        addParam(mpc::boolParam  ("chords_on",  "Chords",     true));
        addParam(mpc::floatParam ("chord_level","Chord Level",0.0f, 100.0f, 70.0f, "%", 0));
        addParam(mpc::boolParam  ("melody_on",  "Melody",     true));
        addParam(mpc::floatParam ("mel_level",  "Mel Level",  0.0f, 100.0f, 60.0f, "%", 0));
        addParam(mpc::floatParam ("brightness", "Brightness", 0.0f, 100.0f, 60.0f, "%", 0));
        addParam(mpc::floatParam ("chord_gate", "Chord Gate", 10.0f, 200.0f, 100.0f, "%", 0));
        addParam(mpc::floatParam ("mel_density","Mel Density",0.0f, 100.0f, 50.0f, "%", 0));
        addParam(mpc::floatParam ("humanize",   "Humanize",   0.0f, 100.0f, 20.0f, "%", 0));
        addParam(mpc::choiceParam("progression","Progression",{"Auto","Prog 1","Prog 2","Prog 3"}, 0));

        // Built-in programs: plain values in parameter order.
        //        vol style key mode cplx dens swing seed play drOn drLv baOn baLv chOn chLv meOn meLv bright gate melD hum
        addProgram("House Groove",  {-6, 5,  9, 0, 50, 70, 0, 42, 0, 1, 80, 1, 80, 1, 70, 1, 60, 60, 100, 50, 20, 0});
        addProgram("Acid Line",     {-6, 9,  9, 0, 65, 80, 0, 303, 0, 1, 85, 1, 90, 1, 40, 1, 45, 75, 100, 40, 10, 0});
        addProgram("Hard Techno",   {-6, 8,  2, 0, 40, 85, 0, 7, 0, 1, 90, 1, 85, 1, 55, 1, 40, 80, 80, 35, 5, 0});
        addProgram("Trance Lift",   {-6, 10, 9, 0, 60, 75, 0, 11, 0, 1, 80, 1, 80, 1, 75, 1, 70, 85, 90, 70, 10, 0});
        addProgram("Boom Bap",      {-6, 4,  2, 0, 55, 65, 0, 92, 0, 1, 80, 1, 75, 1, 70, 1, 55, 35, 120, 45, 35, 0});
        addProgram("Jazz Club",     {-6, 17, 5, 0, 80, 70, 0, 21, 0, 1, 65, 1, 75, 1, 65, 1, 65, 45, 100, 65, 40, 0});
        addProgram("Ambient Pad",   {-6, 22, 0, 0, 70, 50, 0, 5, 0, 0, 80, 1, 60, 1, 80, 1, 55, 40, 160, 35, 20, 0});
        addProgram("Funk Pocket",   {-6, 14, 4, 0, 60, 80, 0, 16, 0, 1, 85, 1, 90, 1, 65, 1, 50, 65, 80, 50, 30, 0});
    }

    void prepare(double sampleRate, int /*maxBlockSize*/) override
    {
        sr_ = (float)sampleRate;
        reset();
    }

    void reset() override
    {
        for (Voice& v : voices_) v = Voice();
        for (DrumVoice& d : drums_) d = DrumVoice();
        bass_ = Voice();
        running_ = false;
        internalPos_ = 0.0;
        keysHeld_ = 0;
        smoothedGain_ = dbToGain(get(kVolume));
    }

    // Style value text shows the suggested tempo: "House · 124 BPM"
    bool formatValue(int index, float plain, std::string& out) override
    {
        if (index == kStyle)
        {
            const int s = mpc::clamp((int)std::lround(plain), 0, kNumStyles - 1);
            out = std::string(kStyles[s].name) + " " + std::to_string(kStyles[s].bpm) + " BPM";
            return true;
        }
        if (index == kSeed) { out = "#" + std::to_string((int)std::lround(plain)); return true; }
        if (index == kProgression)
        {
            const int s = mpc::clamp(getInt(kStyle), 0, kNumStyles - 1);
            const int p = mpc::clamp((int)std::lround(plain), 0, 3);
            const uint32_t seed = (uint32_t)mpc::clamp(getInt(kSeed), 0, 999) + 1u;
            const int idx = p > 0 ? p - 1 : (int)(hash01(seed, 99, s, 77) * 3.0f) % 3;
            out = (p == 0 ? "Auto: " : "") + std::string(kStyles[s].progs[idx].name);
            return true;
        }
        return false;
    }

    void process(mpc::ProcessContext& ctx) override
    {
        const int n = ctx.numFrames;
        float* outL = ctx.outputs[0];
        float* outR = ctx.numOutputs > 1 ? ctx.outputs[1] : nullptr;

        // MIDI: holding a pad/key auditions (and transposes, C = no transpose)
        for (int k = 0; k < ctx.numMidiEvents; ++k)
        {
            const mpc::MidiEvent& e = ctx.midi[k];
            if (e.isNoteOn())
            {
                transpose_ = (int)e.data[1] - 60;
                if (keysHeld_++ == 0) restart_ = true;
            }
            else if (e.isNoteOff()) keysHeld_ = std::max(0, keysHeld_ - 1);
            else if (e.isAllNotesOff()) keysHeld_ = 0;
        }

        const Style& st = kStyles[mpc::clamp(getInt(kStyle), 0, kNumStyles - 1)];
        const float bpm = (ctx.transport.tempoValid && ctx.transport.bpm > 1.0) ? (float)ctx.transport.bpm : 120.0f;
        const double stepsPerSample = (double)bpm / 60.0 / (double)sr_ * 4.0;   // 16ths
        const int play = mpc::clamp(getInt(kPlay), 0, 2);
        const bool hostRunning = ctx.transport.playing && ctx.transport.ppqValid;
        const bool followHost = play != 1 && hostRunning;
        bool run = false;
        double pos = 0.0;
        if (followHost) { run = true; pos = ctx.transport.ppqPos * 4.0; }
        else { run = play == 2 || keysHeld_ > 0; pos = internalPos_; }
        if (run && (!running_ || restart_ || std::fabs(pos - lastPos_) > 1.0))
            nextStep_ = (long long)std::ceil(pos - 1e-7);
        restart_ = false;
        running_ = run;
        if (!run) { for (Voice& v : voices_) if (v.active) v.gateLeft = 0; if (bass_.active) bass_.gateLeft = 0; }

        const float swingSteps = mpc::clamp(st.swing + get(kSwing), 0.0f, 60.0f) * 0.01f * 0.5f;
        const float targetGain = dbToGain(get(kVolume));
        const float stepSamples = (float)(sr_ * 60.0f / bpm / 4.0f);

        for (int i = 0; i < n; ++i)
        {
            if (run)
            {
                const double t = (double)nextStep_ + ((nextStep_ & 1) ? (double)swingSteps : 0.0);
                if (pos >= t) { triggerStep(nextStep_, st, stepSamples); ++nextStep_; }
                pos += stepsPerSample;
            }
            smoothedGain_ += 0.002f * (targetGain - smoothedGain_);
            float l = 0.0f, r = 0.0f;
            renderVoices(l, r);
            renderDrums(l, r);
            outL[i] = limit(l * smoothedGain_);
            if (outR) outR[i] = limit(r * smoothedGain_);
        }
        lastPos_ = pos;
        if (!followHost) internalPos_ = pos;
    }

private:
    static mpc::PluginInfo makeInfo()
    {
        mpc::PluginInfo info;
        info.name         = "HarmonyForge";
        info.vendor       = "Zganine";
        info.uniqueId     = MPC_FOURCC(kUid[0], kUid[1], kUid[2], kUid[3]);
        info.version      = 2000;
        info.isInstrument = true;
        info.numInputs    = 0;
        info.numOutputs   = 2;
        info.tailSamples  = 44100 * 2;
        return info;
    }
    static constexpr char kUid[5] = "Znpu";

    static float dbToGain(float dB) { return std::pow(10.0f, dB / 20.0f); }
    static float limit(float x) { return x / (1.0f + std::fabs(x)); }   // soft clip

    int modeIndex(const Style& st) const
    {
        const int m = getInt(kMode);
        return m == 0 ? st.mode : mpc::clamp(m - 1, 0, 3);
    }
    // MIDI note of a scale degree (degree may exceed 6 / go negative)
    int degreeNote(int key, int mode, int degree, int baseOctaveNote) const
    {
        const int oct = (int)std::floor((float)degree / 7.0f);
        const int d = degree - oct * 7;
        return baseOctaveNote + key + kScales[mode][d] + 12 * oct;
    }
    float velHuman(uint32_t seed, int bar, int step, int salt) const
    {
        const float h = get(kHumanize) * 0.01f;
        return 1.0f - h * 0.45f * hash01(seed, bar, step, salt);
    }
    // Density thinning: downbeats (steps 0/4/8/12) always play.
    bool densityGate(uint32_t seed, int bar, int step, int salt, float density) const
    {
        if ((step & 3) == 0) return true;
        return hash01(seed, bar, step, salt) < 0.15f + 0.85f * density;
    }

    // ---- v2 musical engine (mirrors midi/harmonyforge_midi.py) ----------
    // Quality intervals; index = hfdata quality code (0 = diatonic).
    int chordIntervals(int mode, const ChordSpec& c, float complexity, int* out) const
    {
        static const int kQual[9][4] = {
            {0,0,0,0}, {0,4,7,-1}, {0,3,7,-1}, {0,3,6,-1}, {0,4,7,10},
            {0,4,7,11}, {0,3,7,10}, {0,3,6,10}, {0,5,7,-1} };
        int n = 0;
        if (c.quality == 0)   // diatonic triad (+7th/9th with complexity)
        {
            auto semi = [&](int degree) {
                const int oct = (int)std::floor((float)degree / 7.0f);
                return kScales[mode][degree - oct * 7] + 12 * oct;
            };
            const int base = semi(c.degree);
            for (int k = 0; k < 3; ++k) out[n++] = semi(c.degree + 2 * k) - base;
            if (complexity > 0.35f) out[n++] = semi(c.degree + 6) - base;
            if (complexity > 0.75f) out[n++] = semi(c.degree + 8) - base;
            return n;
        }
        for (int i = 0; i < 4 && kQual[c.quality][i] >= 0; ++i) out[n++] = kQual[c.quality][i];
        if (complexity > 0.35f && c.quality == 1) out[n++] = 11;        // maj -> maj7
        if (complexity > 0.35f && c.quality == 2) out[n++] = 10;        // min -> min7
        if (complexity > 0.75f && c.quality != 3 && c.quality != 7) out[n++] = 14;  // 9th
        return n;
    }
    int chordRootPc(int key, int mode, const ChordSpec& c) const
    {
        return ((key + kScales[mode][c.degree % 7] + c.alter) % 12 + 12) % 12;
    }
    int bassRootNote(int key, int mode, const ChordSpec& c) const
    {
        int note = 36 + key + kScales[mode][c.degree % 7] + c.alter;
        while (note > 50) note -= 12;
        while (note < 34) note += 12;
        return note;
    }
    static int nearestWithPc(int pc, int target, int lo, int hi)
    {
        int best = lo, bestDist = 1000;
        for (int n = lo; n <= hi; ++n)
            if (n % 12 == pc && std::abs(n - target) < bestDist) { best = n; bestDist = std::abs(n - target); }
        return best;
    }
    int snapToScale(int note, int key, int mode) const
    {
        for (int d = 0; d < 7; ++d)
        {
            for (int s = 0; s < 7; ++s) if ((note + d) % 12 == (key + kScales[mode][s]) % 12) return note + d;
            for (int s = 0; s < 7; ++s) if ((note - d) % 12 == (key + kScales[mode][s]) % 12) return note - d;
        }
        return note;
    }

    // Voice-led voicings + motif melody for the whole 8-bar loop, cached.
    void computeCache(const Style& st, int styleIdx, int key, int mode, uint32_t seed,
                      float complexity, float density, float melDensity, int progParam)
    {
        const long long sig = ((long long)styleIdx << 56) | ((long long)(key + 24) << 48) |
            ((long long)mode << 44) | ((long long)seed << 32) |
            ((long long)(int)(complexity * 100) << 24) | ((long long)(int)(density * 100) << 16) |
            ((long long)(int)melDensity << 8) | (long long)progParam;
        if (sig == cacheSig_) return;
        cacheSig_ = sig;
        progIdx_ = progParam > 0 ? mpc::clamp(progParam - 1, 0, 2)
                                 : (int)(hash01(seed, 99, styleIdx, 77) * 3.0f) % 3;
        const Prog& prog = st.progs[progIdx_];

        // Voice leading: inversion per bar minimising voice movement.
        int prev[5] = {0,0,0,0,0}, prevCount = 0;
        for (int bar = 0; bar < 8; ++bar)
        {
            const ChordSpec& c = prog.chords[bar];
            const int rootPc = chordRootPc(key, mode, c);
            int iv[5]; const int n = chordIntervals(mode, c, complexity, iv);
            int options[5][3], optCount[5];
            for (int i = 0; i < n; ++i)
            {
                optCount[i] = 0;
                const int pc = (rootPc + iv[i]) % 12;
                for (int note = 55; note < 75; ++note)
                    if (note % 12 == pc) options[i][optCount[i]++] = note;
            }
            int best[5] = {0,0,0,0,0}, bestScore = 1 << 30;
            int idx[5] = {0,0,0,0,0};
            for (;;)
            {
                int combo[5];
                for (int i = 0; i < n; ++i) combo[i] = options[i][idx[i]];
                // sort (tiny insertion sort) and reject unisons
                for (int i = 1; i < n; ++i) { int v = combo[i], j = i - 1;
                    while (j >= 0 && combo[j] > v) { combo[j + 1] = combo[j]; --j; } combo[j + 1] = v; }
                bool dup = false;
                for (int i = 1; i < n; ++i) if (combo[i] == combo[i - 1]) dup = true;
                if (!dup)
                {
                    int score = 0;
                    for (int i = 0; i < n; ++i)
                    {
                        score += prevCount ? 2 * std::abs(combo[i] - prev[std::min(i, prevCount - 1)])
                                           : 2 * std::abs(combo[i] - 62);
                        score += std::abs(combo[i] - 63);
                    }
                    bool better = score < bestScore;
                    if (score == bestScore)
                        for (int i = 0; i < n; ++i) if (combo[i] != best[i]) { better = combo[i] < best[i]; break; }
                    if (better) { bestScore = score; for (int i = 0; i < n; ++i) best[i] = combo[i]; }
                }
                int pos = n - 1;
                while (pos >= 0 && ++idx[pos] >= optCount[pos]) { idx[pos] = 0; --pos; }
                if (pos < 0) break;
            }
            voicingCount_[bar] = n;
            for (int i = 0; i < n; ++i) { voicing_[bar][i] = best[i]; prev[i] = best[i]; }
            prevCount = n;
        }

        // Motif melody: 2-bar motif, variation, answer, final resolution.
        const float pBase = std::min(0.85f, st.melDensity * 0.01f * (melDensity / 50.0f) *
                                            (0.3f + 0.7f * density));
        auto mask = [&](int motifBar) {
            int bits = 0;
            for (int step = 0; step < 16; ++step)
            {
                const float p = pBase * (step % 4 == 0 ? 1.25f : step % 2 ? 0.55f : 1.0f);
                if (hash01(seed, motifBar, step, 31) < p) bits |= 1 << step;
            }
            return bits;
        };
        const int a = mask(0) | 1, b = mask(1);
        int aVar = a;
        for (int step = 0; step < 16; ++step)
            if (hash01(seed, 2, step, 34) < 0.18f) aVar ^= 1 << step;
        int answer = 0;
        for (int step = 0; step < 16; ++step)
            if ((b >> step) & 1 && hash01(seed, 3, step, 35) < 0.65f) answer |= 1 << step;
        const int finalMask = 1 | (hash01(seed, 7, 8, 35) < density ? 0x100 : 0);
        const int barMasks[8] = { a, b, aVar, answer, a, b, aVar, finalMask };
        int contour[16];
        int ci = hash01(seed, 0, 0, 36) < 0.5f ? 3 : 4;
        for (int pos = 0; pos < 16; ++pos)
        {
            contour[pos] = ci;
            const float h = hash01(seed, 7, pos, 37);
            ci += h < 0.42f ? -1 : h < 0.66f ? 0 : 1;
            ci = mpc::clamp(ci, 0, 4);
        }
        melCount_ = 0;
        int prevNote = -1;
        for (int bar = 0; bar < 8; ++bar)
        {
            const ChordSpec& c = prog.chords[bar];
            const int rootPc = chordRootPc(key, mode, c);
            int iv[6]; const int nIv = chordIntervals(mode, c, complexity, iv);
            iv[nIv] = 12;
            int ordinal = 0;
            for (int step = 0; step < 16; ++step)
            {
                if (!((barMasks[bar] >> step) & 1) || melCount_ >= 160) continue;
                int note; float gate;
                if (bar == 7)
                {
                    const int pc = step == 0 ? ((key % 12) + 12) % 12 : ((key + 7) % 12 + 12) % 12;
                    note = nearestWithPc(pc, prevNote >= 0 ? prevNote : 76, 68, 86);
                    gate = step == 0 ? 14.0f : 6.0f;
                }
                else if (step % 2 == 1 && prevNote >= 0 &&
                         hash01(seed, bar, step, 33) < 0.10f + 0.30f * complexity)
                {
                    const int dir = hash01(seed, bar, step, 38) < 0.5f ? 2 : -2;
                    note = mpc::clamp(snapToScale(prevNote + dir, key, mode), 68, 86);
                    gate = 1.4f;
                }
                else
                {
                    int idx2 = contour[ordinal % 16];
                    if (bar == 2 || bar == 6) idx2 = 4 - idx2;
                    if (bar == 3) idx2 = std::max(0, idx2 - 1);
                    const int interval = iv[std::min(idx2, nIv)];
                    note = nearestWithPc((rootPc + interval) % 12,
                                         prevNote >= 0 ? prevNote : 76, 68, 86);
                    gate = (bar == 3 && step >= 12) ? 2.6f : 1.6f;
                }
                melSeq_[melCount_++] = { bar, step, note, gate };
                prevNote = note;
                ++ordinal;
            }
        }
    }

    void triggerStep(long long absStep, const Style& st, float stepSamples)
    {
        const int step = (int)(absStep & 15);
        const int bar = (int)((absStep >> 4) & 7);          // 8-bar loop
        const int styleIdx = mpc::clamp(getInt(kStyle), 0, kNumStyles - 1);
        const uint32_t seed = (uint32_t)mpc::clamp(getInt(kSeed), 0, 999) + 1u;
        const int key = mpc::clamp(getInt(kKey), 0, 11) + transpose_;
        const int mode = modeIndex(st);
        const float density = get(kDensity) * 0.01f;
        const float complexity = get(kComplexity) * 0.01f;
        const float bright = mpc::clamp(get(kBrightness) * 0.01f + st.bright * 0.3f, 0.0f, 1.0f);
        const unsigned bit = 1u << step;
        computeCache(st, styleIdx, key, mode, seed, complexity, density,
                     get(kMelodyDens), mpc::clamp(getInt(kProgression), 0, 3));
        const Prog& prog = st.progs[progIdx_];
        const ChordSpec& chord = prog.chords[bar];
        const int root = bassRootNote(key, mode, chord);
        const int nextRoot = bassRootNote(key, mode, prog.chords[(bar + 1) & 7]);
        int iv[5]; chordIntervals(mode, chord, complexity, iv);
        const int third = iv[1], fifth = iv[2];

        // ---- drums (+ fills bars 4/8, crash bars 1/5) ---------------------
        if (getBool(kDrumsOn) && (st.kick || st.snare || st.hat))
        {
            const float lv = get(kDrumLevel) * 0.01f;
            if ((st.kick & bit) && densityGate(seed, bar, step, 1, density))
                triggerDrum(0, 0.95f * lv * velHuman(seed, bar, step, 11));
            if ((st.snare & bit) && densityGate(seed, bar, step, 2, density))
                triggerDrum(1, 0.75f * lv * velHuman(seed, bar, step, 12));
            if ((st.hat & bit) && densityGate(seed, bar, step, 3, density))
                triggerDrum(2, ((step & 3) == 2 ? 0.42f : 0.28f) * lv * velHuman(seed, bar, step, 13));
            if ((st.ohat & bit) && densityGate(seed, bar, step, 4, density))
                triggerDrum(3, 0.34f * lv);
            if ((st.perc & bit) && densityGate(seed, bar, step, 5, density))
                triggerDrum(4, 0.45f * lv * velHuman(seed, bar, step, 14));
            if (complexity > 0.55f && !(st.hat & bit) && (step & 1) &&
                hash01(seed, bar, step, 6) < (complexity - 0.55f) * density)
                triggerDrum(2, 0.16f * lv);
            if (bar == 7 && step >= 12 && !(st.snare & bit))
                triggerDrum(1, (0.35f + 0.12f * (step - 12)) * lv);
            if (bar == 3 && step >= 14 && !(st.snare & bit))
                triggerDrum(1, (0.30f + 0.10f * (step - 14)) * lv);
            if (step == 0 && (bar == 0 || bar == 4))
                triggerDrum(5, (bar == 0 ? 0.50f : 0.36f) * lv);
        }

        // ---- bass (follows the chord, approaches the next one) ------------
        if (getBool(kBassOn) && (st.bassMask & bit) && densityGate(seed, bar, step, 7, density))
        {
            const float h = hash01(seed, bar, step, 21);
            int note = root;
            bool slide = false, accent = false;
            int lastBassStep = -1;
            for (int s = 15; s >= 0; --s) if (st.bassMask & (1u << s)) { lastBassStep = s; break; }
            switch (st.bassStyle)
            {
                case kBassRootFifth:
                    if (h < 0.22f * (0.4f + complexity)) note = root + fifth;
                    else if (h > 0.92f) note = root + 12;
                    break;
                case kBassOctave:
                    if (step & 2) note = root + 12;
                    break;
                case kBassWalking:   // root, 3rd, 5th, chromatic approach
                    if ((step & 3) == 0)
                    {
                        const int walk[4] = { root, root + third, root + fifth, nextRoot - 1 };
                        note = walk[(step >> 2) & 3];
                    }
                    break;
                case kBassAcid:      // 303 line: chord-third offsets, slides, accents
                {
                    const int kAcidNotes[8] = { 0, 0, 12, 0, third, 0, 10, 12 };
                    note = root + kAcidNotes[(int)(h * 8.0f) & 7];
                    slide = hash01(seed, bar, step, 22) < 0.35f && bass_.active;
                    accent = hash01(seed, bar, step, 23) < 0.4f;
                    break;
                }
                case kBassOffbeat:
                    if (h > 0.9f && complexity > 0.5f) note = root + 12;
                    break;
                case kBassSyncopated:
                    if (h < 0.3f) note = root + 12;
                    else if (h < 0.45f) note = root + fifth;
                    else if (h > 0.93f) note = root + third;
                    break;
                default: break;      // root only
            }
            if (step == lastBassStep && step >= 12 && complexity > 0.3f &&
                (st.bassStyle == kBassRootFifth || st.bassStyle == kBassSyncopated))
                note = hash01(seed, bar, step, 24) < 0.6f ? nextRoot - 1 : nextRoot - 5;
            const float lv = get(kBassLevel) * 0.01f * (accent ? 1.25f : 1.0f);
            triggerBass(note, lv * velHuman(seed, bar, step, 15),
                        (int)(st.bassGate * stepSamples), bright,
                        st.bassStyle == kBassAcid, slide, accent);
        }

        // ---- chords (voice-led voicings, rhythmic stabs / pads) -----------
        bool chordHit = (st.chordMask & bit) && densityGate(seed, bar, step, 8, density);
        if (step == 0 && (bar == 0 || bar == 4 || bar == 7)) chordHit = true;
        if (getBool(kChordsOn) && chordHit)
        {
            const float lv = get(kChordLevel) * 0.01f;
            const int gate = (int)(st.chordGate * stepSamples * get(kChordGate) * 0.01f);
            const int count = voicingCount_[bar];
            for (int i = 0; i < count; ++i)
            {
                const float pan = count > 1 ? (float)i / (float)(count - 1) : 0.5f;
                triggerVoice(voicing_[bar][i], 1, 0.16f * lv * velHuman(seed, bar, step, 16 + i),
                             gate, bright, pan, st.chordGate > 3.0f);
            }
        }

        // ---- melody (cached motif sequence) --------------------------------
        if (getBool(kMelodyOn))
        {
            for (int i = 0; i < melCount_; ++i)
            {
                if (melSeq_[i].bar != bar || melSeq_[i].step != step) continue;
                const float lv = get(kMelodyLevel) * 0.01f;
                triggerVoice(melSeq_[i].note, 3, 0.30f * lv * velHuman(seed, bar, step, 17),
                             (int)(melSeq_[i].gate * stepSamples), bright, 0.5f, false);
                break;
            }
        }
    }

    Voice& allocVoice()
    {
        Voice* best = &voices_[0];
        for (Voice& v : voices_)
        {
            if (!v.active) return v;
            if (v.age < best->age) best = &v;
        }
        return *best;
    }

    void setupSvf(Voice& v, float cutoffHz, float q)
    {
        // Chamberlin SVF goes unstable at high F: clamp cutoff and F hard.
        v.cutoffBase = mpc::clamp(cutoffHz, 40.0f, 6500.0f);
        v.svfF = std::min(0.9f, 2.0f * std::sin(kPi * v.cutoffBase / sr_));
        v.svfQ = std::max(0.35f, q);
    }

    void triggerVoice(int note, int wave, float gain, int gateSamples, float bright, float pan, bool pad)
    {
        Voice& v = allocVoice();
        v = Voice();
        v.active = true;
        v.wave = wave;
        v.phase = 0.0f;
        v.phaseInc = v.targetInc = mpc::noteToHz((float)note) / sr_;
        v.env = 0.0f;
        v.attackRate = 1.0f / (pad ? 0.08f * sr_ : 0.004f * sr_);
        v.decayCoef = std::exp(-1.0f / ((pad ? 0.6f : 0.18f) * sr_));
        v.sustain = pad ? 0.75f : 0.25f;
        v.releaseCoef = std::exp(-1.0f / ((pad ? 0.5f : 0.12f) * sr_));
        v.gateLeft = std::max(64, gateSamples);
        v.gain = gain;
        v.panL = std::sqrt(1.0f - pan);
        v.panR = std::sqrt(pan);
        v.age = ++ageCounter_;
        setupSvf(v, 500.0f + bright * bright * 9000.0f, 1.2f);
    }

    void triggerBass(int note, float gain, int gateSamples, float bright, bool acid, bool slide, bool accent)
    {
        const float inc = mpc::noteToHz((float)note) / sr_;
        if (slide && bass_.active)
        {
            // 303 slide: keep the envelope/filter running, glide the pitch
            bass_.targetInc = inc;
            bass_.glideCoef = 1.0f - std::exp(-1.0f / (0.06f * sr_));
            bass_.gateLeft = std::max(bass_.gateLeft, gateSamples);
            return;
        }
        bass_ = Voice();
        bass_.active = true;
        bass_.wave = acid ? 1 : 2;                 // acid saw, else square+sub feel
        bass_.phaseInc = bass_.targetInc = inc;
        bass_.env = 0.0f;
        bass_.attackRate = 1.0f / (0.003f * sr_);
        bass_.decayCoef = std::exp(-1.0f / ((acid ? 0.16f : 0.25f) * sr_));
        bass_.sustain = acid ? 0.35f : 0.6f;
        bass_.releaseCoef = std::exp(-1.0f / (0.08f * sr_));
        bass_.gateLeft = std::max(64, gateSamples);
        bass_.gain = 0.5f * gain;
        bass_.panL = bass_.panR = 0.7071f;
        bass_.age = ++ageCounter_;
        // resonant filter; acid gets an envelope sweep on the cutoff
        setupSvf(bass_, (acid ? 300.0f : 250.0f) + bright * bright * (acid ? 3500.0f : 1800.0f),
                 acid ? 0.35f : 0.9f);
        bass_.cutoffEnvAmt = acid ? (accent ? 2600.0f : 1400.0f) : 300.0f;
    }

    void triggerDrum(int type, float gain)
    {
        DrumVoice* slot = &drums_[type];
        DrumVoice& d = *slot;
        d = DrumVoice();
        d.active = true;
        d.type = type;
        d.gain = gain;
        d.noise = 22222u + (uint32_t)type * 7919u + ageCounter_;
        switch (type)
        {
            case 0: d.freq = 150.0f; d.freqEnd = 46.0f; d.pitchCoef = std::exp(-1.0f / (0.045f * sr_));
                    d.decayCoef = std::exp(-1.0f / (0.16f * sr_)); break;                    // kick
            case 1: d.freq = 190.0f; d.freqEnd = 150.0f; d.pitchCoef = std::exp(-1.0f / (0.03f * sr_));
                    d.decayCoef = std::exp(-1.0f / (0.09f * sr_)); break;                    // snare
            case 2: d.decayCoef = std::exp(-1.0f / (0.035f * sr_)); break;                   // closed hat
            case 3: d.decayCoef = std::exp(-1.0f / (0.28f * sr_)); break;                    // open hat
            case 5: d.decayCoef = std::exp(-1.0f / (0.45f * sr_)); break;                    // crash
            default: d.decayCoef = std::exp(-1.0f / (0.11f * sr_)); break;                   // perc/clap
        }
        d.env = 1.0f;
    }

    float renderVoiceSample(Voice& v)
    {
        if (!v.active) return 0.0f;
        if (v.glideCoef > 0.0f) v.phaseInc += v.glideCoef * (v.targetInc - v.phaseInc);
        float osc = oscSample(v.wave, v.phase);
        if (v.wave == 2) osc = 0.6f * osc + 0.7f * std::sin(2.0f * kPi * v.phase);   // square + sub sine (bass)
        v.phase += v.phaseInc;
        if (v.phase >= 1.0f) v.phase -= 1.0f;
        // envelope
        if (v.gateLeft > 0)
        {
            --v.gateLeft;
            if (v.env < 1.0f) v.env = std::min(1.0f, v.env + v.attackRate);
            else v.env = v.sustain + (v.env - v.sustain) * v.decayCoef;
        }
        else
        {
            v.env *= v.releaseCoef;
            if (v.env < 0.0005f) { v.active = false; return 0.0f; }
        }
        // acid cutoff envelope: recompute SVF coefficient from env level
        if (v.cutoffEnvAmt > 0.0f)
        {
            const float fc = mpc::clamp(v.cutoffBase + v.cutoffEnvAmt * v.env * v.env, 40.0f, 6500.0f);
            v.svfF = std::min(0.9f, 2.0f * std::sin(kPi * fc / sr_));
        }
        const float in = osc * v.env;
        v.svfLow += v.svfF * v.svfBand;
        const float high = in - v.svfLow - v.svfQ * v.svfBand;
        v.svfBand += v.svfF * high;
        if (!std::isfinite(v.svfLow) || !std::isfinite(v.svfBand)) { v.svfLow = v.svfBand = 0.0f; return 0.0f; }
        return v.svfLow * v.gain;
    }

    void renderVoices(float& l, float& r)
    {
        for (Voice& v : voices_)
        {
            if (!v.active) continue;
            const float s = renderVoiceSample(v);
            l += s * v.panL;
            r += s * v.panR;
        }
        if (bass_.active)
        {
            const float s = renderVoiceSample(bass_);
            l += s * bass_.panL;
            r += s * bass_.panR;
        }
    }

    void renderDrums(float& l, float& r)
    {
        for (DrumVoice& d : drums_)
        {
            if (!d.active) continue;
            d.noise = d.noise * 1664525u + 1013904223u;
            const float noise = ((float)((d.noise >> 9) & 0x7FFFFFu) / 4194304.0f) - 1.0f;
            float s = 0.0f;
            switch (d.type)
            {
                case 0:   // kick: pitch-dropping sine + click
                    d.freq = d.freqEnd + (d.freq - d.freqEnd) * d.pitchCoef;
                    d.phase += d.freq / sr_;
                    if (d.phase >= 1.0f) d.phase -= 1.0f;
                    s = std::sin(2.0f * kPi * d.phase) + 0.25f * noise * d.env * d.env;
                    break;
                case 1:   // snare: noise + body tone
                    d.freq = d.freqEnd + (d.freq - d.freqEnd) * d.pitchCoef;
                    d.phase += d.freq / sr_;
                    if (d.phase >= 1.0f) d.phase -= 1.0f;
                    s = 0.7f * noise + 0.5f * std::sin(2.0f * kPi * d.phase);
                    break;
                case 2: case 3:   // hats: high-passed noise
                {
                    const float hp = noise - d.prevIn + 0.92f * d.hpState;
                    d.prevIn = noise; d.hpState = hp;
                    s = 0.55f * hp;
                    break;
                }
                default:  // perc/clap: band-ish noise burst
                {
                    const float hp = noise - d.prevIn + 0.75f * d.hpState;
                    d.prevIn = noise; d.hpState = hp;
                    s = 0.6f * hp;
                    break;
                }
            }
            s *= d.env * d.gain;
            d.env *= d.decayCoef;
            if (d.env < 0.0005f) d.active = false;
            l += s * 0.7071f;
            r += s * 0.7071f;
        }
    }

    Voice voices_[24];
    Voice bass_;
    DrumVoice drums_[6];
    float sr_ = 44100.0f;
    float smoothedGain_ = 0.5f;
    int keysHeld_ = 0;
    int transpose_ = 0;
    bool running_ = false, restart_ = false;
    double internalPos_ = 0.0, lastPos_ = 0.0;
    long long nextStep_ = 0;
    uint32_t ageCounter_ = 0;
    // v2 musical cache (recomputed when style/key/mode/seed/params change)
    long long cacheSig_ = -1;
    int voicing_[8][5] = {};
    int voicingCount_[8] = {};
    struct MelNote { int bar, step, note; float gate; };
    MelNote melSeq_[160] = {};
    int melCount_ = 0;
    int progIdx_ = 0;
};

MPC_PLUGIN_ENTRY(HarmonyForge)
