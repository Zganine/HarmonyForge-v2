#!/usr/bin/env python3
"""HarmonyForge v2 - generateur MIDI compagnon (Python stdlib uniquement).

Le plugin MPC HarmonyForge ne peut pas envoyer de MIDI aux pistes de la
Force, et le SDK ne documente aucune ecriture de fichier par le plugin.
Ce script reproduit donc le meme moteur musical (memes styles, memes
progressions connues, meme seed, boucle de 8 mesures) et ecrit un fichier
.mid multi-pistes importable dans la Force / MPC :

  piste 1 : accords (voice leading)      canal 1
  piste 2 : basse (suit les accords)     canal 2
  piste 3 : melodie (suit les accords)   canal 3
  piste 4 : batterie General MIDI        canal 10

Exemples :
  python3 harmonyforge_midi.py --style House --key A --seed 42
  python3 harmonyforge_midi.py --style Acid --key C --seed 303 --out acid.mid
  python3 harmonyforge_midi.py --list-styles
  python3 harmonyforge_midi.py --pack ./pack-midi
"""
import argparse
import itertools
import os
import struct
import sys

# --------------------------------------------------------------------------
# Donnees musicales (partagees avec le plugin : voir gen_cpp_tables.py)
# --------------------------------------------------------------------------
SCALES = [  # 0 Majeur, 1 Mineur, 2 Dorien, 3 Mixolydien
    [0, 2, 4, 5, 7, 9, 11],
    [0, 2, 3, 5, 7, 8, 10],
    [0, 2, 3, 5, 7, 9, 10],
    [0, 2, 4, 5, 7, 9, 10],
]
MODE_NAMES = ["Major", "Minor", "Dorian", "Mixolydian"]
KEY_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Qualites d'accord : intervalles en demi-tons depuis la fondamentale.
QUALITIES = {
    "maj":   [0, 4, 7],
    "min":   [0, 3, 7],
    "dim":   [0, 3, 6],
    "dom7":  [0, 4, 7, 10],
    "maj7":  [0, 4, 7, 11],
    "min7":  [0, 3, 7, 10],
    "m7b5":  [0, 3, 6, 10],
    "sus":   [0, 5, 7],
    # "dia" = triade diatonique du mode (calculee)
}
QUAL_CODES = ["dia", "maj", "min", "dim", "dom7", "maj7", "min7", "m7b5", "sus"]

# Styles de basse
BASS_ROOT, BASS_ROOT_FIFTH, BASS_OCTAVE, BASS_WALKING = 0, 1, 2, 3
BASS_ACID, BASS_OFFBEAT, BASS_SYNCOPATED = 4, 5, 6

# Un style : nom, bpm suggere, mode prefere, swing %, masques 16 pas
# (kick, snare, hat, ohat, perc, basse, accords), style de basse,
# gate accords (pas), gate basse (pas), densite melodie, brightness,
# progressions connues : (nom, "degre[+/-alteration]:qualite x8 mesures")
STYLES = [
    dict(name="Pop", bpm=100, mode=0, swing=0, kick=0x0501, snare=0x1010, hat=0x5555, ohat=0x4000, perc=0x0000, bass=0x0501, chord=0x0101, bass_style=BASS_ROOT_FIFTH, cgate=4.0, bgate=2.0, mel=50, bright=0.2, progs=[
        ("Axis I-V-vi-IV", "0:maj 4:maj 5:min 3:maj 0:maj 4:maj 3:maj 4:maj"),
        ("vi-IV-I-V", "5:min 3:maj 0:maj 4:maj 5:min 3:maj 1:min 4:maj"),
        ("Doo-wop I-vi-IV-V", "0:maj 5:min 3:maj 4:maj 0:maj 5:min 1:min 4:maj"),
    ]),
    dict(name="Rock", bpm=140, mode=0, swing=0, kick=0x0501, snare=0x1010, hat=0x5555, ohat=0x4000, perc=0x0000, bass=0x5555, chord=0x1111, bass_style=BASS_ROOT, cgate=4.0, bgate=1.2, mel=40, bright=0.3, progs=[
        ("I-IV-V", "0:maj 3:maj 4:maj 3:maj 0:maj 3:maj 4:maj 4:maj"),
        ("I-bVII-IV", "0:maj 6-1:maj 3:maj 3:maj 0:maj 6-1:maj 3:maj 4:maj"),
        ("vi-IV-I-V ballade", "5:min 3:maj 0:maj 4:maj 5:min 3:maj 0:maj 4:maj"),
    ]),
    dict(name="Hip-Hop", bpm=90, mode=1, swing=12, kick=0x0481, snare=0x1010, hat=0x5555, ohat=0x0000, perc=0x8000, bass=0x0481, chord=0x0001, bass_style=BASS_ROOT_FIFTH, cgate=8.0, bgate=2.5, mel=35, bright=-0.1, progs=[
        ("i-VI-III-VII", "0:min 5:maj 2:maj 6:maj 0:min 5:maj 2:maj 6:maj"),
        ("Andalou i-VII-VI-V", "0:min 6:maj 5:maj 4:dom7 0:min 6:maj 5:maj 4:dom7"),
        ("i-iv-VI-V", "0:min 3:min 5:maj 4:dom7 0:min 3:min 5:maj 4:dom7"),
    ]),
    dict(name="Trap", bpm=140, mode=1, swing=4, kick=0x0441, snare=0x0100, hat=0xFFFF, ohat=0x4000, perc=0x0808, bass=0x0441, chord=0x0001, bass_style=BASS_ROOT, cgate=16.0, bgate=6.0, mel=30, bright=0.0, progs=[
        ("i-VI-VII", "0:min 0:min 5:maj 6:maj 0:min 0:min 5:maj 6:maj"),
        ("i-bII sombre", "0:min 0:min 1-1:maj 0:min 0:min 0:min 1-1:maj 4:dom7"),
        ("i-iv-VI-V", "0:min 3:min 5:maj 4:dom7 0:min 3:min 5:maj 4:dom7"),
    ]),
    dict(name="Boom Bap", bpm=92, mode=1, swing=18, kick=0x0401, snare=0x1010, hat=0x5555, ohat=0x0000, perc=0x8080, bass=0x1401, chord=0x0081, bass_style=BASS_ROOT_FIFTH, cgate=4.0, bgate=2.0, mel=30, bright=-0.3, progs=[
        ("ii-V-i jazz sample", "1:m7b5 4:dom7 0:min7 0:min7 1:m7b5 4:dom7 0:min7 4:dom7"),
        ("i-iv-VI-VII", "0:min 3:min 5:maj 6:maj 0:min 3:min 5:maj 6:maj"),
        ("i-VI-III-VII", "0:min 5:maj 2:maj 6:maj 0:min 5:maj 3:min 4:dom7"),
    ]),
    dict(name="House", bpm=124, mode=1, swing=2, kick=0x1111, snare=0x0000, hat=0x5555, ohat=0x4444, perc=0x1010, bass=0x4444, chord=0x0404, bass_style=BASS_OFFBEAT, cgate=1.2, bgate=1.6, mel=45, bright=0.2, progs=[
        ("i-VI-III-VII", "0:min 5:maj 2:maj 6:maj 0:min 5:maj 2:maj 6:maj"),
        ("i-iv-VI-VII", "0:min 3:min 5:maj 6:maj 0:min 3:min 5:maj 6:maj"),
        ("i-VII-VI-VII", "0:min 6:maj 5:maj 6:maj 0:min 6:maj 5:maj 4:dom7"),
    ]),
    dict(name="Deep House", bpm=122, mode=2, swing=6, kick=0x1111, snare=0x0000, hat=0x4444, ohat=0x0000, perc=0x1010, bass=0x4444, chord=0x0481, bass_style=BASS_ROOT_FIFTH, cgate=4.0, bgate=2.0, mel=50, bright=-0.1, progs=[
        ("i-IV dorien", "0:min7 3:maj7 0:min7 3:maj7 0:min7 3:maj7 1:min7 4:dom7"),
        ("ii-V-i", "1:min7 4:dom7 0:min7 3:maj7 1:min7 4:dom7 0:min7 0:min7"),
        ("i-VII-VI-IV", "0:min7 6:maj7 5:dia 3:maj7 0:min7 6:maj7 3:maj7 4:dom7"),
    ]),
    dict(name="Techno", bpm=132, mode=1, swing=0, kick=0x1111, snare=0x1000, hat=0x4444, ohat=0x4000, perc=0x4444, bass=0x4444, chord=0x8080, bass_style=BASS_OFFBEAT, cgate=1.0, bgate=1.6, mel=25, bright=0.1, progs=[
        ("i-VI-VII", "0:min 0:min 5:maj 6:maj 0:min 0:min 5:maj 6:maj"),
        ("i-bII phrygien", "0:min 0:min 1-1:maj 0:min 0:min 0:min 1-1:maj 0:min"),
        ("i-iv", "0:min 0:min 3:min 3:min 0:min 0:min 3:min 4:dom7"),
    ]),
    dict(name="Hard Techno", bpm=150, mode=1, swing=0, kick=0x1111, snare=0x1010, hat=0xFFFF, ohat=0x4444, perc=0x5555, bass=0x4444, chord=0x1010, bass_style=BASS_OFFBEAT, cgate=1.0, bgate=1.8, mel=20, bright=0.4, progs=[
        ("i-bII", "0:min 0:min 0:min 1-1:maj 0:min 0:min 1-1:maj 0:min"),
        ("i-VII-VI-VII", "0:min 6:maj 5:maj 6:maj 0:min 6:maj 5:maj 6:maj"),
        ("Andalou rapide", "0:min 6:maj 5:maj 4:dom7 0:min 6:maj 5:maj 4:dom7"),
    ]),
    dict(name="Acid", bpm=135, mode=1, swing=0, kick=0x1111, snare=0x0000, hat=0x4444, ohat=0x4000, perc=0x1010, bass=0xFFFF, chord=0x0001, bass_style=BASS_ACID, cgate=8.0, bgate=0.9, mel=35, bright=0.3, progs=[
        ("i-iv-VI", "0:min 0:min 3:min 5:maj 0:min 0:min 3:min 5:maj"),
        ("Andalou i-VII-VI-V", "0:min 6:maj 5:maj 4:dom7 0:min 6:maj 5:maj 4:dom7"),
        ("i-bII", "0:min 1-1:maj 0:min 0:min 0:min 1-1:maj 6:maj 4:dom7"),
    ]),
    dict(name="Trance", bpm=138, mode=1, swing=0, kick=0x1111, snare=0x1010, hat=0x4444, ohat=0x4444, perc=0x5555, bass=0x4444, chord=0x5555, bass_style=BASS_OFFBEAT, cgate=0.9, bgate=1.6, mel=70, bright=0.4, progs=[
        ("Anthem i-VI-III-VII", "0:min 5:maj 2:maj 6:maj 0:min 5:maj 2:maj 6:maj"),
        ("i-VII-VI-VII", "0:min 6:maj 5:maj 6:maj 0:min 6:maj 5:maj 6:maj"),
        ("i-iv-VI-VII", "0:min 3:min 5:maj 6:maj 0:min 3:min 6:maj 4:dom7"),
    ]),
    dict(name="Drum & Bass", bpm=174, mode=1, swing=3, kick=0x0401, snare=0x1010, hat=0xFFFF, ohat=0x4000, perc=0x8080, bass=0x4401, chord=0x0401, bass_style=BASS_OCTAVE, cgate=4.0, bgate=2.0, mel=45, bright=0.2, progs=[
        ("i-VI-iv-VII", "0:min 5:maj 3:min 6:maj 0:min 5:maj 3:min 6:maj"),
        ("i-i-VI-VII", "0:min 0:min 5:maj 6:maj 0:min 0:min 5:maj 4:dom7"),
        ("Andalou", "0:min 6:maj 5:maj 4:dom7 0:min 6:maj 5:maj 4:dom7"),
    ]),
    dict(name="Dubstep", bpm=140, mode=1, swing=0, kick=0x0081, snare=0x0100, hat=0x5555, ohat=0x4000, perc=0x0800, bass=0x0481, chord=0x0101, bass_style=BASS_ROOT, cgate=4.0, bgate=3.0, mel=30, bright=0.0, progs=[
        ("i-VI-V", "0:min 0:min 5:maj 4:dom7 0:min 0:min 5:maj 4:dom7"),
        ("i-bII", "0:min 0:min 1-1:maj 0:min 0:min 5:maj 1-1:maj 4:dom7"),
        ("i-iv-VI-VII", "0:min 3:min 5:maj 6:maj 0:min 3:min 5:maj 6:maj"),
    ]),
    dict(name="Electro", bpm=128, mode=1, swing=0, kick=0x0441, snare=0x1010, hat=0x5555, ohat=0x4444, perc=0x0808, bass=0x1449, chord=0x0404, bass_style=BASS_SYNCOPATED, cgate=1.2, bgate=1.4, mel=55, bright=0.3, progs=[
        ("i-VII-VI-VII", "0:min 6:maj 5:maj 6:maj 0:min 6:maj 5:maj 6:maj"),
        ("i-iv-VI-V", "0:min 3:min 5:maj 4:dom7 0:min 3:min 5:maj 4:dom7"),
        ("i-VI-III-VII", "0:min 5:maj 2:maj 6:maj 0:min 5:maj 2:maj 6:maj"),
    ]),
    dict(name="Funk", bpm=105, mode=2, swing=8, kick=0x0481, snare=0x1010, hat=0xFFFF, ohat=0x4000, perc=0x0808, bass=0x1449, chord=0x0489, bass_style=BASS_SYNCOPATED, cgate=0.8, bgate=1.2, mel=45, bright=0.2, progs=[
        ("i7-IV7 vamp", "0:dom7 0:dom7 3:dom7 3:dom7 0:dom7 0:dom7 3:dom7 4:dom7"),
        ("i-IV dorien", "0:min7 3:maj7 0:min7 3:maj7 0:min7 3:maj7 1:min7 4:dom7"),
        ("ii-V-I funk", "1:min7 4:dom7 0:dom7 3:dom7 1:min7 4:dom7 0:dom7 0:dom7"),
    ]),
    dict(name="Disco", bpm=118, mode=2, swing=2, kick=0x1111, snare=0x1010, hat=0x4444, ohat=0x4444, perc=0x5555, bass=0x5555, chord=0x4444, bass_style=BASS_OCTAVE, cgate=1.0, bgate=1.2, mel=55, bright=0.3, progs=[
        ("ii-V-I-IV", "1:min7 4:dom7 0:maj7 3:maj7 1:min7 4:dom7 0:maj7 5:min7"),
        ("i-IV dorien", "0:min7 3:maj7 0:min7 3:maj7 0:min7 3:maj7 1:min7 4:dom7"),
        ("IV-V-iii-vi", "3:maj7 4:dom7 2:min7 5:min7 3:maj7 4:dom7 0:maj7 0:maj7"),
    ]),
    dict(name="Soul / R&B", bpm=85, mode=0, swing=10, kick=0x0401, snare=0x1010, hat=0x5555, ohat=0x0000, perc=0x0080, bass=0x0481, chord=0x0101, bass_style=BASS_ROOT_FIFTH, cgate=6.0, bgate=2.5, mel=60, bright=-0.1, progs=[
        ("I-vi-ii-V", "0:maj7 5:min7 1:min7 4:dom7 0:maj7 5:min7 1:min7 4:dom7"),
        ("IV-iii-vi-ii", "3:maj7 2:min7 5:min7 1:min7 3:maj7 2:min7 1:min7 4:dom7"),
        ("I-IV-iii-VI", "0:maj7 3:maj7 2:min7 5:dom7 0:maj7 3:maj7 1:min7 4:dom7"),
    ]),
    dict(name="Jazz", bpm=120, mode=2, swing=25, kick=0x0101, snare=0x0480, hat=0x9111, ohat=0x0000, perc=0x0000, bass=0x1111, chord=0x0484, bass_style=BASS_WALKING, cgate=2.0, bgate=3.6, mel=65, bright=-0.1, progs=[
        ("ii-V-I-vi", "1:min7 4:dom7 0:maj7 5:min7 1:min7 4:dom7 0:maj7 0:maj7"),
        ("I-vi-ii-V rhythm changes", "0:maj7 5:min7 1:min7 4:dom7 0:maj7 5:min7 1:min7 4:dom7"),
        ("iii-VI-ii-V", "2:min7 5:dom7 1:min7 4:dom7 0:maj7 5:min7 1:min7 4:dom7"),
    ]),
    dict(name="Blues", bpm=95, mode=3, swing=22, kick=0x0101, snare=0x1010, hat=0x5555, ohat=0x0000, perc=0x0000, bass=0x1111, chord=0x1111, bass_style=BASS_WALKING, cgate=3.0, bgate=3.4, mel=55, bright=0.0, progs=[
        ("Blues 8 mesures", "0:dom7 0:dom7 3:dom7 0:dom7 4:dom7 3:dom7 0:dom7 4:dom7"),
        ("Blues quick change", "0:dom7 3:dom7 0:dom7 0:dom7 3:dom7 3:dom7 0:dom7 4:dom7"),
        ("Blues mineur", "0:min7 0:min7 3:min7 0:min7 5:maj7 4:dom7 0:min7 4:dom7"),
    ]),
    dict(name="Reggae / Dub", bpm=75, mode=1, swing=5, kick=0x0100, snare=0x0100, hat=0x5555, ohat=0x0000, perc=0x0101, bass=0x0909, chord=0x4444, bass_style=BASS_ROOT_FIFTH, cgate=0.7, bgate=2.0, mel=40, bright=-0.2, progs=[
        ("i-VII", "0:min 6:maj 0:min 6:maj 0:min 6:maj 5:maj 6:maj"),
        ("i-iv", "0:min 3:min 0:min 3:min 0:min 3:min 5:maj 4:dom7"),
        ("VI-VII-i", "5:maj 6:maj 0:min 0:min 5:maj 6:maj 0:min 0:min"),
    ]),
    dict(name="Latino", bpm=95, mode=1, swing=0, kick=0x4141, snare=0x4848, hat=0x5555, ohat=0x0000, perc=0x5555, bass=0x4141, chord=0x0101, bass_style=BASS_ROOT_FIFTH, cgate=4.0, bgate=1.8, mel=55, bright=0.2, progs=[
        ("Andalou i-VII-VI-V", "0:min 6:maj 5:maj 4:dom7 0:min 6:maj 5:maj 4:dom7"),
        ("i-iv-V", "0:min 3:min 4:dom7 4:dom7 0:min 3:min 4:dom7 0:min"),
        ("ii-V-i", "1:m7b5 4:dom7 0:min 0:min 1:m7b5 4:dom7 0:min 4:dom7"),
    ]),
    dict(name="Afrobeat", bpm=110, mode=2, swing=6, kick=0x0501, snare=0x9010, hat=0xFFFF, ohat=0x0000, perc=0xA2A4, bass=0x0449, chord=0x0481, bass_style=BASS_SYNCOPATED, cgate=2.0, bgate=1.6, mel=60, bright=0.1, progs=[
        ("i-IV dorien", "0:min7 3:maj7 0:min7 3:maj7 0:min7 3:maj7 0:min7 3:maj7"),
        ("i-II", "0:min7 1:maj7 0:min7 1:maj7 0:min7 1:maj7 3:maj7 4:dom7"),
        ("i-VII-IV", "0:min7 6:maj7 3:maj7 3:maj7 0:min7 6:maj7 3:maj7 4:dom7"),
    ]),
    dict(name="Ambient", bpm=70, mode=0, swing=0, kick=0x0000, snare=0x0000, hat=0x0000, ohat=0x0000, perc=0x0000, bass=0x0001, chord=0x0001, bass_style=BASS_ROOT, cgate=16.0, bgate=14.0, mel=25, bright=-0.3, progs=[
        ("I-V-vi-IV lent", "0:maj7 4:maj 5:min7 3:maj7 0:maj7 4:maj 3:maj7 4:maj"),
        ("I-IVmaj7", "0:maj7 3:maj7 0:maj7 3:maj7 5:min7 3:maj7 0:maj7 0:maj7"),
        ("vi-IV-I-V", "5:min7 3:maj7 0:maj7 4:maj 5:min7 3:maj7 0:maj7 4:maj"),
    ]),
    dict(name="Lo-Fi", bpm=75, mode=1, swing=20, kick=0x0401, snare=0x1010, hat=0x5555, ohat=0x0000, perc=0x8000, bass=0x0401, chord=0x0101, bass_style=BASS_ROOT_FIFTH, cgate=6.0, bgate=2.5, mel=40, bright=-0.5, progs=[
        ("ii-V-i jazzy", "1:m7b5 4:dom7 0:min7 0:min7 1:m7b5 4:dom7 0:min7 5:maj7"),
        ("iv-VII-III-VI", "3:min7 6:maj7 2:maj7 5:maj7 3:min7 6:maj7 2:maj7 4:dom7"),
        ("i-VI-III-VII", "0:min7 5:maj7 2:maj7 6:maj7 0:min7 5:maj7 3:min7 4:dom7"),
    ]),
]


def parse_prog(text):
    """'0:maj 6-1:maj ...' -> [(degre, alteration, qualite), ...] x8"""
    out = []
    for tok in text.split():
        lhs, qual = tok.split(":")
        alter = 0
        if "-" in lhs[1:]:
            deg, alt = lhs.split("-", 1)
            alter = -int(alt)
        elif "+" in lhs:
            deg, alt = lhs.split("+", 1)
            alter = int(alt)
        else:
            deg = lhs
        out.append((int(deg), alter, qual))
    assert len(out) == 8, text
    return out


for _st in STYLES:
    _st["progs"] = [(name, parse_prog(text)) for name, text in _st["progs"]]

# --------------------------------------------------------------------------
# Moteur musical (miroir du plugin C++)
# --------------------------------------------------------------------------


def hash01(seed, bar, step, salt):
    h = (seed * 2654435761 + (bar * 64 + step) * 40503 + salt * 0x9E3779B9) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0x5BD1E995) & 0xFFFFFFFF
    h ^= h >> 15
    return (h & 0xFFFFFF) / 16777216.0


def scale_semi(mode, degree):
    """Demi-tons d'un degre de gamme (degre libre, octaves incluses)."""
    octv, d = divmod(degree, 7)
    return SCALES[mode][d] + 12 * octv


def chord_root_pc(key, mode, chord):
    deg, alter, _ = chord
    return (key + SCALES[mode][deg % 7] + alter) % 12


def chord_intervals(mode, chord, complexity):
    """Intervalles de l'accord (extensions selon complexity 0..1)."""
    deg, alter, qual = chord
    if qual == "dia":
        base = scale_semi(mode, deg)
        iv = [scale_semi(mode, deg + 2 * k) - base for k in range(3)]
        if complexity > 0.35:
            iv.append(scale_semi(mode, deg + 6) - base)
        if complexity > 0.75:
            iv.append(scale_semi(mode, deg + 8) - base)
        return iv
    iv = list(QUALITIES[qual])
    if complexity > 0.35 and qual == "maj":
        iv.append(11)
    if complexity > 0.35 and qual == "min":
        iv.append(10)
    if complexity > 0.75 and qual not in ("dim", "m7b5"):
        iv.append(14)  # 9e
    return iv


def bass_root_note(key, mode, chord):
    deg, alter, _ = chord
    note = 36 + key + SCALES[mode][deg % 7] + alter
    while note > 50:
        note -= 12
    while note < 34:
        note += 12
    return note


def voicings(key, mode, chords, complexity):
    """Voice leading : renversements qui minimisent le mouvement des voix."""
    result, prev = [], None
    for chord in chords:
        root_pc = chord_root_pc(key, mode, chord)
        iv = chord_intervals(mode, chord, complexity)
        options = []
        for i in iv:
            pc = (root_pc + i) % 12
            options.append([n for n in range(55, 75) if n % 12 == pc])
        best, best_score = None, None
        for combo in itertools.product(*options):
            if len(set(combo)) != len(combo):
                continue
            combo = tuple(sorted(combo))
            if prev is None:
                score = sum(abs(n - 62) for n in combo) * 2
            else:
                padded = list(prev) + [prev[-1]] * max(0, len(combo) - len(prev))
                score = sum(abs(a - b) for a, b in zip(combo, padded[:len(combo)])) * 2
            score += sum(abs(n - 63) for n in combo)
            if best_score is None or score < best_score or (score == best_score and combo < best):
                best, best_score = combo, score
        result.append(list(best))
        prev = best
    return result


def nearest_with_pc(pc, target, lo, hi):
    cands = [n for n in range(lo, hi + 1) if n % 12 == pc]
    return min(cands, key=lambda n: (abs(n - target), n))


def snap_to_scale(note, key, mode):
    pcs = {(key + s) % 12 for s in SCALES[mode]}
    for d in range(0, 7):
        if (note + d) % 12 in pcs:
            return note + d
        if (note - d) % 12 in pcs:
            return note - d
    return note


def melody_events(style, key, mode, chords, seed, complexity, density, mel_density, humanize):
    """Motif 2 mesures repete/varie (question/reponse), resolution finale.

    Notes d'accord sur les temps forts, notes de passage sur temps faibles.
    """
    p_base = min(0.85, style["mel"] * 0.01 * (mel_density / 50.0) * (0.3 + 0.7 * density))

    def mask(motif_bar):
        bits = 0
        for step in range(16):
            p = p_base * (1.25 if step % 4 == 0 else 0.55 if step % 2 else 1.0)
            if hash01(seed, motif_bar, step, 31) < p:
                bits |= 1 << step
        return bits

    a, b = mask(0), mask(1)
    a |= 1  # la phrase commence toujours sur le temps
    a_var = a
    for step in range(16):
        if hash01(seed, 2, step, 34) < 0.18:
            a_var ^= 1 << step
    answer = 0
    for step in range(16):
        if (b >> step) & 1 and hash01(seed, 3, step, 35) < 0.65:
            answer |= 1 << step
    final = 1 | (0x100 if hash01(seed, 7, 8, 35) < density else 0)
    bar_masks = [a, b, a_var, answer, a, b, a_var, final]

    # Contour du motif : marche sur les indices de notes d'accord (0..4)
    contour = []
    idx = 3 if hash01(seed, 0, 0, 36) < 0.5 else 4
    for pos in range(16):
        contour.append(idx)
        h = hash01(seed, 7, pos, 37)
        idx += -1 if h < 0.42 else 0 if h < 0.66 else 1
        idx = max(0, min(4, idx))

    events, prev = [], None
    for bar in range(8):
        chord = chords[bar]
        root_pc = chord_root_pc(key, mode, chord)
        tones = chord_intervals(mode, chord, complexity) + [12]
        ordinal = 0
        for step in range(16):
            if not (bar_masks[bar] >> step) & 1:
                continue
            if bar == 7:
                pc = key if step == 0 else (key + 7) % 12
                note = nearest_with_pc(pc, prev if prev else 76, 68, 86)
                gate = 14.0 if step == 0 else 6.0
            elif step % 2 == 1 and prev is not None and \
                    hash01(seed, bar, step, 33) < 0.10 + 0.30 * complexity:
                # note de passage (gamme) entre deux notes d'accord
                direction = 2 if hash01(seed, bar, step, 38) < 0.5 else -2
                note = snap_to_scale(prev + direction, key, mode)
                note = max(68, min(86, note))
                gate = 1.4
            else:
                ci = contour[ordinal % 16]
                if bar in (2, 6):
                    ci = 4 - ci  # variation en miroir
                if bar == 3:
                    ci = max(0, ci - 1)  # reponse descendante
                interval = tones[min(ci, len(tones) - 1)]
                pc = (root_pc + interval) % 12
                note = nearest_with_pc(pc, prev if prev else 76, 68, 86)
                gate = 2.6 if bar == 3 and step >= 12 else 1.6
            vel = int(96 * (1.0 - humanize * 0.45 * hash01(seed, bar, step, 17)))
            events.append(dict(bar=bar, step=step, note=note, gate=gate, vel=max(30, vel)))
            prev = note
            ordinal += 1
    return events


def generate(style_idx, key=9, mode_param=0, seed_param=42, complexity=0.5,
             density=0.7, mel_density=50.0, humanize=0.2, prog_param=0):
    """Genere les evenements des 8 mesures, toutes couches.

    Retourne dict(prog_name, chords, drums, bass, chords_ev, melody, style,
    mode) ; evenements = dict(bar, step, note/type, gate, vel, slide, accent).
    """
    style = STYLES[style_idx]
    mode = style["mode"] if mode_param == 0 else mode_param - 1
    seed = seed_param + 1
    progs = style["progs"]
    if prog_param > 0:
        prog_idx = min(prog_param - 1, len(progs) - 1)
    else:
        prog_idx = int(hash01(seed, 99, style_idx, 77) * len(progs)) % len(progs)
    prog_name, chords = progs[prog_idx]
    voicing = voicings(key, mode, chords, complexity)

    def vel_h(bar, step, salt, base):
        return max(25, int(base * (1.0 - humanize * 0.45 * hash01(seed, bar, step, salt))))

    def dens_gate(bar, step, salt):
        return step % 4 == 0 or hash01(seed, bar, step, salt) < 0.15 + 0.85 * density

    drums, bass, chords_ev = [], [], []
    has_drums = style["kick"] or style["snare"] or style["hat"]
    for bar in range(8):
        chord = chords[bar]
        root = bass_root_note(key, mode, chord)
        iv = chord_intervals(mode, chord, complexity)
        third, fifth = iv[1], iv[2]
        next_root = bass_root_note(key, mode, chords[(bar + 1) % 8])
        bass_steps = [s for s in range(16) if (style["bass"] >> s) & 1]
        for step in range(16):
            bit = 1 << step
            # ---- batterie (+ fills mesures 4 et 8, crash mesure 1/5)
            if has_drums:
                if style["kick"] & bit and dens_gate(bar, step, 1):
                    drums.append(dict(bar=bar, step=step, type=0, vel=vel_h(bar, step, 11, 112)))
                if style["snare"] & bit and dens_gate(bar, step, 2):
                    drums.append(dict(bar=bar, step=step, type=1, vel=vel_h(bar, step, 12, 100)))
                if style["hat"] & bit and dens_gate(bar, step, 3):
                    drums.append(dict(bar=bar, step=step, type=2,
                                      vel=vel_h(bar, step, 13, 74 if step % 4 == 2 else 54)))
                if style["ohat"] & bit and dens_gate(bar, step, 4):
                    drums.append(dict(bar=bar, step=step, type=3, vel=66))
                if style["perc"] & bit and dens_gate(bar, step, 5):
                    drums.append(dict(bar=bar, step=step, type=4, vel=vel_h(bar, step, 14, 72)))
                if complexity > 0.55 and not (style["hat"] & bit) and step % 2 and \
                        hash01(seed, bar, step, 6) < (complexity - 0.55) * density:
                    drums.append(dict(bar=bar, step=step, type=2, vel=36))
                if bar == 7 and step >= 12 and not (style["snare"] & bit):
                    drums.append(dict(bar=bar, step=step, type=1, vel=55 + (step - 12) * 14))
                if bar == 3 and step in (14, 15) and not (style["snare"] & bit):
                    drums.append(dict(bar=bar, step=step, type=1, vel=48 + (step - 14) * 12))
                if step == 0 and bar in (0, 4):
                    drums.append(dict(bar=bar, step=step, type=5, vel=88 if bar == 0 else 64))
            # ---- basse (suit l'accord, approche vers la mesure suivante)
            if style["bass"] & bit and dens_gate(bar, step, 7):
                h = hash01(seed, bar, step, 21)
                note, slide, accent = root, False, False
                bs = style["bass_style"]
                last_hit = step == max(bass_steps) if bass_steps else False
                if bs == BASS_WALKING and step % 4 == 0:
                    walk = [root, root + third, root + fifth, next_root - 1]
                    note = walk[(step // 4) % 4]
                elif bs == BASS_ACID:
                    offsets = [0, 0, 12, 0, third, 0, 10, 12]
                    note = root + offsets[int(h * 8) & 7]
                    slide = hash01(seed, bar, step, 22) < 0.35
                    accent = hash01(seed, bar, step, 23) < 0.4
                elif bs == BASS_OCTAVE:
                    if step & 2:
                        note = root + 12
                elif bs == BASS_SYNCOPATED:
                    if h < 0.30:
                        note = root + 12
                    elif h < 0.45:
                        note = root + fifth
                    elif h > 0.93:
                        note = root + third
                elif bs == BASS_ROOT_FIFTH:
                    if h < 0.22 * (0.4 + complexity):
                        note = root + fifth
                    elif h > 0.92:
                        note = root + 12
                elif bs == BASS_OFFBEAT:
                    if h > 0.9 and complexity > 0.5:
                        note = root + 12
                # approche chromatique / quinte vers l'accord suivant
                if last_hit and step >= 12 and bs in (BASS_ROOT_FIFTH, BASS_SYNCOPATED) \
                        and complexity > 0.3:
                    note = next_root - 1 if hash01(seed, bar, step, 24) < 0.6 else next_root - 5
                bass.append(dict(bar=bar, step=step, note=note, gate=style["bgate"],
                                 vel=vel_h(bar, step, 15, 118 if accent else 104),
                                 slide=slide, accent=accent))
            # ---- accords (voice leading, stab final mesure 8)
            chord_hit = bool(style["chord"] & bit) and dens_gate(bar, step, 8)
            if bar in (0, 4, 7) and step == 0:
                chord_hit = True
            if chord_hit:
                for i, n in enumerate(voicing[bar]):
                    chords_ev.append(dict(bar=bar, step=step, note=n,
                                          gate=style["cgate"],
                                          vel=vel_h(bar, step, 16 + i, 84)))
    melody = melody_events(style, key, mode, chords, seed, complexity,
                           density, mel_density, humanize)
    return dict(style=style, mode=mode, prog_name=prog_name, prog_idx=prog_idx,
                chords=chords, voicings=voicing, drums=drums, bass=bass,
                chords_ev=chords_ev, melody=melody)


# --------------------------------------------------------------------------
# Ecriture MIDI (format 1, PPQ 480, stdlib uniquement)
# --------------------------------------------------------------------------
PPQ = 480
STEP_TICKS = PPQ // 4  # double-croche
GM_DRUMS = {0: 36, 1: 38, 2: 42, 3: 46, 4: 39, 5: 49}  # kick snare hat ohat clap crash


def _vlq(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _track(events):
    """events: [(tick, ordre, bytes)] -> chunk MTrk"""
    data, last = b"", 0
    for tick, _, payload in sorted(events, key=lambda e: (e[0], e[1])):
        data += _vlq(tick - last) + payload
        last = tick
    data += _vlq(0) + b"\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(data)) + data


def _note_events(channel, notes, swing_steps):
    """notes: [(bar, step, note, gate_steps, vel)] avec swing sur pas impairs."""
    raw = []
    for bar, step, note, gate, vel in notes:
        start = (bar * 16 + step) * STEP_TICKS
        if step % 2:
            start += int(swing_steps * STEP_TICKS)
        end = start + max(30, int(gate * STEP_TICKS) - 12)
        raw.append([start, end, note, max(1, min(127, vel))])
    # tronquer les notes qui se chevauchent a hauteur egale
    raw.sort()
    for i in range(len(raw)):
        for j in range(i + 1, len(raw)):
            if raw[j][0] >= raw[i][1]:
                break
            if raw[j][2] == raw[i][2]:
                raw[i][1] = max(raw[i][0] + 24, raw[j][0] - 6)
    events = []
    for start, end, note, vel in raw:
        events.append((start, 1, bytes([0x90 | channel, note, vel])))
        events.append((end, 0, bytes([0x80 | channel, note, 0])))
    return events


def write_midi(path, gen, bpm, key, swing_pct, title):
    style = gen["style"]
    swing_steps = max(0.0, min(60.0, style["swing"] + swing_pct)) * 0.01 * 0.5
    us_per_beat = int(60_000_000 / bpm)
    meta = [
        (0, 0, b"\xff\x03" + _vlq(len(title)) + title.encode("utf-8", "replace")),
        (0, 1, b"\xff\x51\x03" + us_per_beat.to_bytes(3, "big")),
        (0, 2, b"\xff\x58\x04\x04\x02\x18\x08"),
        (8 * 16 * STEP_TICKS, 3, b"\xff\x2f\x00"),
    ]
    def named_track(name, channel, program, notes):
        ev = [(0, 0, b"\xff\x03" + _vlq(len(name)) + name.encode())]
        if program is not None:
            ev.append((0, 1, bytes([0xC0 | channel, program])))
        ev += _note_events(channel, notes, swing_steps)
        return _track(ev)

    tracks = [_track(meta)]
    tracks.append(named_track("HarmonyForge Chords", 0, 89,
                  [(e["bar"], e["step"], e["note"], e["gate"], e["vel"]) for e in gen["chords_ev"]]))
    bass_prog = 87 if style["bass_style"] == BASS_ACID else 38
    tracks.append(named_track("HarmonyForge Bass", 1, bass_prog,
                  [(e["bar"], e["step"], e["note"], e["gate"], e["vel"]) for e in gen["bass"]]))
    tracks.append(named_track("HarmonyForge Melody", 2, 81,
                  [(e["bar"], e["step"], e["note"], e["gate"], e["vel"]) for e in gen["melody"]]))
    tracks.append(named_track("HarmonyForge Drums", 9, None,
                  [(e["bar"], e["step"], GM_DRUMS[e["type"]], 0.9, e["vel"]) for e in gen["drums"]]))
    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), PPQ)
    with open(path, "wb") as f:
        f.write(header + b"".join(tracks))
    return path


def slug(text):
    return "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")


def make_file(style_name, key_name="A", mode_name="Auto", seed=42, tempo=None,
              complexity=50, density=70, mel_density=50, humanize=20,
              progression=0, swing=0, out=None):
    style_idx = next(i for i, s in enumerate(STYLES) if s["name"].lower() == style_name.lower())
    key = KEY_NAMES.index(key_name.upper().replace("DB", "C#").replace("EB", "D#")
                            .replace("GB", "F#").replace("AB", "G#").replace("BB", "A#"))
    mode_param = 0 if mode_name.lower() == "auto" else \
        [m.lower() for m in MODE_NAMES].index(mode_name.lower()) + 1
    gen = generate(style_idx, key, mode_param, seed, complexity / 100.0,
                   density / 100.0, float(mel_density), humanize / 100.0, progression)
    bpm = tempo or gen["style"]["bpm"]
    if out is None:
        out = "harmonyforge-%s-%s-seed%d.mid" % (slug(style_name), KEY_NAMES[key].replace("#", "s"), seed)
    title = "HarmonyForge %s %s %s seed %d - %s" % (
        style_name, KEY_NAMES[key], MODE_NAMES[gen["mode"]], seed, gen["prog_name"])
    write_midi(out, gen, bpm, key, swing, title)
    return out, gen, bpm


FAVORITES = ["House", "Acid", "Hard Techno", "Trance", "Hip-Hop", "Jazz"]


def make_pack(directory):
    os.makedirs(directory, exist_ok=True)
    files = []
    for style in STYLES:
        out = os.path.join(directory, "harmonyforge-%s-a-seed42.mid" % slug(style["name"]))
        make_file(style["name"], out=out)
        files.append(out)
    for name in FAVORITES:
        for seed in (7, 303):
            out = os.path.join(directory, "harmonyforge-%s-a-seed%d.mid" % (slug(name), seed))
            make_file(name, seed=seed, out=out)
            files.append(out)
    return files


def main(argv=None):
    ap = argparse.ArgumentParser(description="HarmonyForge v2 - generateur MIDI 8 mesures")
    ap.add_argument("--style", default="House", help="style (voir --list-styles)")
    ap.add_argument("--key", default="A", help="tonalite : C, C#, D ... B")
    ap.add_argument("--mode", default="Auto", help="Auto, Major, Minor, Dorian, Mixolydian")
    ap.add_argument("--seed", type=int, default=42, help="graine 0..999 (meme seed = meme idee)")
    ap.add_argument("--tempo", type=int, default=None, help="BPM (defaut : tempo suggere du style)")
    ap.add_argument("--complexity", type=int, default=50)
    ap.add_argument("--density", type=int, default=70)
    ap.add_argument("--mel-density", type=int, default=50)
    ap.add_argument("--humanize", type=int, default=20)
    ap.add_argument("--progression", type=int, default=0,
                    help="0 = choisie par le seed, 1..3 = progression precise")
    ap.add_argument("--swing", type=int, default=0, help="swing ajoute (%)")
    ap.add_argument("--out", default=None, help="fichier .mid de sortie")
    ap.add_argument("--list-styles", action="store_true")
    ap.add_argument("--pack", default=None, help="generer le pack complet dans ce dossier")
    args = ap.parse_args(argv)

    if args.list_styles:
        for s in STYLES:
            progs = " ; ".join(n for n, _ in s["progs"])
            print("%-14s %3d BPM  %s" % (s["name"], s["bpm"], progs))
        return 0
    if args.pack:
        files = make_pack(args.pack)
        print("%d fichiers MIDI generes dans %s" % (len(files), args.pack))
        return 0
    try:
        out, gen, bpm = make_file(args.style, args.key, args.mode, args.seed,
                                  args.tempo, args.complexity, args.density,
                                  args.mel_density, args.humanize,
                                  args.progression, args.swing, args.out)
    except (StopIteration, ValueError) as exc:
        print("Erreur : style/tonalite/mode inconnu (%s). Voir --list-styles." % exc,
              file=sys.stderr)
        return 2
    print("%s : %s, %s %s, %d BPM, progression '%s', 8 mesures "
          "(accords %d notes, basse %d, melodie %d, batterie %d hits)"
          % (out, args.style, args.key, MODE_NAMES[gen["mode"]], bpm,
             gen["prog_name"], len(gen["chords_ev"]), len(gen["bass"]),
             len(gen["melody"]), len(gen["drums"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
