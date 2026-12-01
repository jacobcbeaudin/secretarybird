# Secretarybird: acknowledgements

Secretarybird $version (source commit $commit) is built on the work below. Each package's licence text is in this
app, at the path given (inside `Secretarybird.app/Contents/Resources/`). Everything here is used unmodified.

## The speech model

Speech recognition: **Parakeet TDT 0.6B v2** by NVIDIA, licensed under the Creative Commons Attribution 4.0
International licence (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/), converted to MLX format by
mlx-community. Used unmodified.

- Original model: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2
- MLX conversion: https://huggingface.co/mlx-community/parakeet-tdt-0.6b-v2, revision $model_revision
- The model is not part of this app: Secretarybird downloads it from Hugging Face to your Mac.
- The licensor offers the model as-is and as-available, and makes no representations or warranties of any kind
  concerning it (CC BY 4.0 section 5).

The check's test clip is LibriSpeech test-clean utterance 1089-134686-0014, from LibriSpeech by Vassil Panayotov,
Guoguo Chen, Daniel Povey and Sanjeev Khudanpur (https://www.openslr.org/12), licensed CC BY 4.0, stored as FLAC.

The ordinary-words list behind the dictionary's guard is made from SCOWL (Spell Checker Oriented Word Lists) by
Kevin Atkinson, release 2020.12.07 (http://wordlist.aspell.net/), under its permissive licence. Its copyright and
permission notice are in `python/$site/secretarybird/assets/wordlist/LICENSE.txt`.

## Libraries under the GNU Lesser General Public License

Two libraries in this app are licensed under the GNU LGPL version 2.1. Each is a separate file that the app loads
at run time, and you may replace it with your own build of the same library (then re-sign the app ad-hoc with
`codesign --force --deep --sign - Secretarybird.app`). You may modify and reverse-engineer this app as far as
needed to debug such changes. The full LGPL 2.1 text is in the paths below.

- **libsndfile $libsndfile_version** (LGPL-2.1-or-later), by Erik de Castro Lopo and contributors, loaded through
  python-soundfile. File: `python/$site/_soundfile_data/libsndfile_arm64.dylib`. Licence:
  `python/$site/_soundfile_data/COPYING`. Source: https://github.com/libsndfile/libsndfile (tag $libsndfile_version).
  It contains FLAC, Ogg, Vorbis and Opus (BSD) and LAME and mpg123 (LGPL); their copyrights and source links are in
  `python/$site/licensing/license_notes.md`.
- **libsoxr $libsoxr_version** (LGPL-2.1-or-later), by Rob Sykes, statically linked into python-soxr $soxr_version by
  KEUM Myungchul (LGPL-2.1-or-later), which is the file `python/$site/soxr/soxr_ext.abi3.so`. Licences:
  `python/$site/soxr-$soxr_version.dist-info/licenses/`. Source: https://github.com/dofuuz/python-soxr (tag
  v$soxr_version, which includes libsoxr).

On request, the source code of these two libraries as shipped is available from the person who gave you this app.

## Python packages

Among them: **MLX** and mlx-metal by the MLX contributors at Apple (MIT), which run the model; **parakeet-mlx**
(Apache-2.0, https://github.com/senstella/parakeet-mlx), which loads it; and **PyObjC** by Ronald Oussoren and
contributors (MIT), which reaches macOS. **sqlcipher3** (zlib) keeps the history encrypted: it holds SQLite (public
domain), **SQLCipher** by Zetetic LLC (BSD-style; `Licenses/sqlcipher3/SQLCipher.md`) and **OpenSSL 3** by the
OpenSSL Project (Apache-2.0; `Licenses/sqlcipher3/OpenSSL.txt`), linked in statically.

$pypi_table

## The Python runtime and its libraries (conda-forge)

The interpreter is CPython $python_version from conda-forge. Each licence text is in `Licenses/conda/<name>/`.

$conda_table

## Missing licence files

$missing
