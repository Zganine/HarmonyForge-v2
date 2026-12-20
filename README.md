# HarmonyForge v2 — générateur d'accords, basse, mélodie et rythmes

Instrument génératif pour Akai MPC / Force (MPC OS 3.10.1 ou plus récent),
par **Zganine**. Construit avec le SDK officiel
[inmusic-software/mpc-plugin-builder-sdk](https://github.com/inmusic-software/mpc-plugin-builder-sdk)
(licence MIT).

HarmonyForge joue un « groupe » généré en **boucle de 8 mesures**,
synchronisé au transport de la MPC :

- **Progressions d'accords connues par style** : 3 progressions célèbres ou
  typiques par style (ex. Pop I–V–vi–IV, Jazz ii–V–I, Blues 8 mesures,
  Trance i–VI–III–VII, Andalou i–VII–VI–V…), choisies par le **Seed** ou
  directement avec le paramètre **Progression** (Auto / Prog 1 / 2 / 3, le
  nom de la progression s'affiche). Les accords sont conduits en
  **voice leading** (renversements doux, pas de sauts incohérents) ;
- **Mélodie cohérente** : motif de 2 mesures répété avec variations
  (question / réponse), notes d'accord sur les temps forts, notes de
  passage sur les temps faibles, résolution sur la tonique en mesure 8 ;
- **Basse qui suit les accords** : fondamentales, tierces/quintes du vrai
  accord, walking, syncopes, offbeat, ligne **acid type 303** (slides,
  accents, filtre résonant), et **approches chromatiques** vers l'accord
  de la mesure suivante ;
- **Batterie synthétisée** (kick, snare, charleys, percussions) avec
  **fills** en mesures 4 et 8 et crash en mesures 1 et 5 ;
- **Fichiers MIDI** : voir ci-dessous.

> Limite de la plateforme : un plugin MPC ne peut pas envoyer de MIDI aux
> pistes de la MPC, et le SDK ne prévoit pas d'écriture de fichier par le
> plugin. HarmonyForge est donc un instrument autonome qui produit son
> propre son ; pour récupérer les notes en MIDI, utilisez le générateur
> compagnon (même moteur, mêmes progressions, même seed).

## Styles inclus (24, 3 progressions chacun)

Pop, Rock, Hip-Hop, Trap, Boom Bap, House, Deep House, Techno,
**Hard Techno**, **Acid**, **Trance**, Drum & Bass, Dubstep, Electro, Funk,
Disco, Soul / R&B, Jazz, Blues, Reggae / Dub, Latino, Afrobeat, Ambient,
Lo-Fi.

Chaque style définit ses patterns (16 pas), son swing, son mode préféré et
un **tempo suggéré** affiché à côté du nom (ex. « House 124 BPM »). Le tempo
réel reste celui du projet MPC. 8 presets intégrés : House Groove,
Acid Line, Hard Techno, Trance Lift, Boom Bap, Jazz Club, Ambient Pad,
Funk Pocket.

## Contrôles

Page **STYLE** : Style, Key (tonalité), Mode, Play, Complexity (extensions
d'accords 7e/9e, mouvements de basse, ghost notes), Density, Swing,
**Seed** (changez le numéro pour régénérer : progression, motif, variations ;
la boucle reste stable tant qu'il ne change pas), Brightness, Chord Gate,
Mel Density, Humanize, Volume, **Progression**.

Page **LAYERS** : activation et volume de chaque couche (Drums, Bass,
Chords, Melody) + accès rapide Style/Density/Complexity/Seed/Volume.

**Play** : *Transport* = joue quand la MPC joue, verrouillé sur la position
du morceau (la boucle fait 8 mesures : réglez la longueur de séquence sur
8 mesures pour l'entendre en entier) ; à l'arrêt, maintenir un pad/une
touche permet d'écouter et de transposer (Do = pas de transposition).
*Hold Key* = joue seulement touche maintenue. *Always* = joue en continu.

## Fichiers MIDI (générateur compagnon)

Le dossier `midi/` contient :

- **`harmonyforge_midi.py`** : générateur en Python (bibliothèque standard
  uniquement, rien à installer). Il reproduit le moteur du plugin : mêmes
  styles, progressions, seed, tonalité → fichier `.mid` multi-pistes de
  8 mesures (accords canal 1, basse canal 2, mélodie canal 3, batterie
  General MIDI canal 10), tempo et swing inclus.

  ```
  python3 harmonyforge_midi.py --list-styles
  python3 harmonyforge_midi.py --style House --key A --seed 42
  python3 harmonyforge_midi.py --style Acid --key C --seed 303 --out acid.mid
  python3 harmonyforge_midi.py --style Jazz --key F --progression 1
  ```

  Options : `--style --key --mode --seed --tempo --complexity --density
  --mel-density --humanize --progression --swing --out`.

- **`pack-midi/`** : 36 fichiers `.mid` prêts à l'emploi (1 par style en
  La, seed 42, + seeds 7 et 303 pour House, Acid, Hard Techno, Trance,
  Hip-Hop, Jazz).

### Importer un .mid dans la Force

1. Copiez le fichier `.mid` sur une clé USB / carte SD et branchez-la.
2. Sur la Force : **Menu → Browser**, naviguez jusqu'au fichier `.mid`.
3. Chargez-le (double-tap / Load) : la MPC crée une séquence avec les
   pistes du fichier (accords, basse, mélodie, batterie). Assignez ensuite
   vos propres sons/plugins à chaque piste — par exemple la basse acid sur
   votre TD-3 via MIDI out, les accords sur l'Hydrasynth, etc.
4. Réglez le tempo du projet sur celui du style (indiqué dans le nom du
   preset / `--list-styles`) si besoin.

Astuce : réglez le plugin et le générateur sur le même style/tonalité/seed,
vous obtenez en MIDI exactement l'idée que vous entendez dans HarmonyForge,
prête à retravailler piste par piste.

## Installation du plugin sur la Force

1. **Sauvegardez votre projet** avant de tester (voir avertissement).
2. Sur la Force : **Preferences → Enhancements (Beta)** → activez
   *Enable Enhancements* et *External Plugin Support*.
   (MPC OS 3.10.1 minimum ; conçu pour 3.11.)
3. Copiez le dossier `Zganine - VST - HarmonyForge` dans un dossier nommé
   exactement **`VST2 Plugins`** à la racine d'une clé USB ou carte SD
   (le dossier `install-usb/` du projet est déjà prêt).
4. Branchez la clé sur la Force, redémarrez-la (ou rescannez les plugins),
   puis chargez HarmonyForge depuis le navigateur, catégorie
   **External Plugins**, sur une piste instrument.
5. Séquence de 8 mesures, tempo du projet = tempo suggéré du style, Play.

## Avertissement

Les plugins tiers tournent **à l'intérieur** de l'application MPC, sans
protection anti-crash : un bug peut geler ou redémarrer la machine.
Sauvegardez votre projet avant le premier test. En cas de problème, retirez
le dossier du plugin de la clé USB et redémarrez. inMusic/Akai ne teste ni
ne supporte les plugins tiers. HarmonyForge ne fonctionne pas sur le
MPC Sample (qui ne charge que des effets).

## Build (développement)

```
cd midi && python3 gen_cpp_tables.py   # régénère les tables C++ depuis le moteur Python
cd ../sdk
python3 tools/build.py plugins/HarmonyForge
.sdk-tools/host_sim plugins/HarmonyForge/build/native/harmonyforge.so test --wav plugins/HarmonyForge/build/test.wav
cd ../midi && python3 harmonyforge_midi.py --pack pack-midi && python3 validate_midi.py pack-midi
```

Le build produit les versions 32-bit (Force, MPC X/Live/One/Key…) et 64-bit
(MPC Live III, XL…) dans `plugins/HarmonyForge/build/Zganine - VST - HarmonyForge/`.

## État et code source

Version 2.0.0. Le plugin a été testé en simulation (host simulator du SDK,
balayage des 24 styles) ; le test sur hardware Akai Force/MPC réel est en
cours. Ce dépôt contient le code source (C++, ui.json, plugin.json), le
générateur MIDI compagnon en Python et les instructions d'installation.
Les binaires compilés (.so), les archives .zip, les fichiers .mid et les
démos audio ne sont pas inclus dans ce dépôt.

Pour compiler : placer ce projet dans `plugins/HarmonyForge/` d'un clone du
SDK officiel inmusic-software/mpc-plugin-builder-sdk, puis lancer
`python tools/build.py plugins/HarmonyForge`. MPC OS 3.10.1 ou plus récent
requis, avec Enable Enhancements + External Plugin Support activés
(Preferences > Enhancements (Beta)). Le plugin ne peut pas envoyer de MIDI
vers les pistes MPC ni écrire de fichiers : c'est un instrument autonome ;
utilisez le générateur compagnon `midi/harmonyforge_midi.py` pour obtenir
des fichiers MIDI.

Licence : MIT.
