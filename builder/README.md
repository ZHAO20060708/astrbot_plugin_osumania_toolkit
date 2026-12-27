# Rebuild the native MinaCalc runner

Run `bash builder/build_official_runner.sh` inside the target Linux environment with `g++` installed. It writes `algorithm/ett/official_minacalc_runner-aarch64` on ARM64 and the existing `official_minacalc_runner` name on x86-64. The ARM64 binary shipped here was built on Debian 13 with GCC 14 in the AstrBot 4.29.3 container.

The runner wrapper comes from `LeoBlackMT/nonebot-plugin-osumania-toolkit`, commit `fff821e54e34c7a9649588ec758ead5353e9f2f5`, file `builder/official_minacalc_runner.cpp`.

The bundled build sources come from `etternagame/etterna` tag `v0.75.1`, commit `2d706147cc4bcf95a8ceb24dc4f4129be207f803`. Only `src/Etterna/MinaCalc`, `NoteDataStructures.h` and the ARM SIMD compatibility header are required. Licenses are in `../LICENSES/etterna-MIT.txt` and `etterna/extern/sse2neon/LICENSE`.

One build-only adjustment surrounds `load_calc_params_from_disk(true)` in `MinaCalc.cpp` with the same `!STANDALONE_CALC && !PHPCALC` guard as its definition. Standalone builds cannot load Etterna XML parameters. No rating formulas were changed.

The x86-64 and Windows binaries remain the plugin's original binaries. `ETT_MINACALC_RUNNER` still overrides the selected executable. Rebuild on the intended system when targeting a different C library or architecture.
