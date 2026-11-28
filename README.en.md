---
title: hdr-gainmap User Guide
slug: hdr-gainmap-en
summary: Turn 8-bit SDR illustrations into six HDR deliverables by estimating a lighting-driven gain weight q (which may be zero), then setting the PQ peak with peak_nits.
description: hdr-gainmap does not use AI brightening. It detects light sources, computes multi-scale diffuse and 8-direction beams, and turns a smooth lighting field into a per-pixel gain weight q. The PQ peak is derived from the image unless overridden. It writes Ultra HDR JPEG, 16-bit PNG, 10/12-bit HEIC, 12-bit AVIF and 24-bit JPEG XL, all in PQ + BT.2020, quality first, with built-in container validation.
---

**Language / 语言**：**English** (current) · [简体中文](README.md)

# hdr-gainmap

Turn 8-bit SDR illustrations into HDR masters: one command produces Ultra HDR JPEG, 16-bit PNG, 10/12-bit HEIC, 12-bit AVIF and 24-bit JPEG XL. The PQ peak is derived from the image by default and can be pinned with `--peak-nits`; the per-pixel gain weight `q` is decided by the scene lighting and may be zero — there is no fixed floor and no preset.

## Examples

Source `1777789210281_x4_animejanai.png` (originally 12960×5420, 8-bit SDR; shown here downscaled to 1600×669 for the page, and the measurements below use that downscale):

![Source illustration](docs/images/sample-source.jpg)

Top: SDR source; bottom: an approximate SDR-screen preview of the HDR master (`gainmap.render_preview`). Each row keeps the full width instead of squeezing two panels side by side. The preview shows *where* the lift happens, not real luminance on an HDR display:

![SDR source and HDR preview](docs/images/sample-compare.jpg)

HDR preview on its own:

![HDR preview](docs/images/sample-hdr-preview.jpg)

The embedded gain map written by `--debug` (full-resolution RGB; whiter = more lift). Water ripples, hair and bubble highlights gain; the night sky and shadows stay near zero:

![Gain map](docs/images/sample-gainmap.png)

Decoding: `gain = 2 ** (pixel / 255 * GainMapMax)` per channel, `HDR linear = SDR linear × gain`. With a three-channel map each channel carries its own maximum.

## How it works: one lighting map, six containers

SDR pixels are linearised with the sRGB EOTF into `L_sdr`, then multiplied by a per-pixel gain weight `q ∈ [0,1]` derived from the scene lighting:

```text
L_hdr,c = 203 · L_sdr,c · 2 ** (gmax · q · w_c · tint_c)
gmax    = log2(peak_nits / 203)
```

`q` is not "emission"; it is the gain weight produced by a smooth lighting field: illumination, irradiance, local highlights, white and ambient each contribute. A flat grey surface that no source reaches has `q = 0`; strong highlights and sparkle have `q → 1`. `w_c` is the light-colour weight and `tint_c` corrects surface tint; both only make small per-channel adjustments. The result is converted to BT.2020 and PQ-encoded in cd/m².

All six outputs share the same `q` and the same set of `gmax_c`; only the container, bit depth and chroma sampling differ.

* **PQ is absolute luminance**: `L_hdr` is scaled against SDR white = 203 nits ([BT.2408-9](https://www.itu.int/dms_pub/itu-r/opb/rep/R-REP-BT.2408-9-2026-PDF-E.pdf), [EBU R 167](https://qc.ebu.io/apps/r167/)). 203 nits sits near 0.58 of the PQ signal, so a PQ file dropped into an SDR viewer looks grey — that is a missing HDR pipeline, not a broken file. The default peak is derived from the image (about 565 nits for the sample); `--peak-nits 1000` gives `gmax ≈ 2.30`.
* **Ultra HDR stores no second HDR image**: 8-bit SDR base + 8-bit RGB gain map. The map is normalised in log2 to `[0, GainMapMax]`; decoders interpolate by display headroom and multiply, channel by channel ([Ultra HDR spec](https://developer.android.com/media/platform/hdr-image-format), [ISO/IEC 21496-1](https://www.iso.org/standard/86775.html)).
* **The other five formats** store HDR samples directly; SDR fallback is the viewer's tone mapping.

## Six outputs

| Format   | Bit depth / codec                                                      | Typical use                            |
| -------- | ---------------------------------------------------------------------- | -------------------------------------- |
| `jpeg`   | 8-bit sRGB base + 8-bit RGB gain map, MPF + XMP `hdrgm` + 141-byte ISO | Ultra HDR, suffix `.jpeg`              |
| `png`    | 16-bit RGB + PQ (`cICP 9/16/0/1`) + `mDCV` + `cLLI`                    | lossless master, post-production       |
| `heic10` | 10-bit HEVC Main10 4:4:4 (`nclx 9/16/9`)                               | widest support (Win/macOS/iOS/Android) |
| `heic12` | 12-bit HEVC Main12 4:4:4 (`nclx 9/16/9`)                               | highest depth, needs decoder support   |
| `avif`   | 12-bit AV1 4:4:4 (`nclx 9/16/9`, auto-fallback)                        | small files, web / sharing             |
| `jxl`    | 24-bit JPEG XL, PQ + BT.2020 (`--override_bitdepth=24`)                | deep lossless master, needs cjxl       |

Container bytes, metadata placement and compatibility traps are covered in documents 05–09 under [docs/](docs/README.md).

## What problem it solves

Inverse tone mapping (ITM) models trained on photographs misbehave on anime flat shading: blotchy gain inside flat fills, entire line art glowing, clipped whites staying white. SDR illustrations have **already clipped** their highlights — there is no hidden detail to "recover".

So the goal is not to recover highlight detail but to distribute the extra HDR headroom by lighting:

* **source cores and strong highlights** (lamps, spikes, eye glints, water sparkle) have `q` near 1 and reach close to `peak_nits`;
* **lit and diffuse surfaces** get a medium gain, decided by multi-scale diffuse, beams and the illumination test;
* **flat regions no source reaches** have `q = 0` and stay at 203 nits;
* **large bright areas** are lifted only if they are lit or specular — not because they happen to be white.

## Algorithm: sources → diffuse/beams → illumination test → q

The pipeline lives in `light.py`, `gainmap.py` and `gpufield.py`. `analyze()` runs once at 640 px and returns five full-resolution fields: `irradiance`, `ao`, `depth`, `light_color` and `rays`. There are no normals, screen-space visibility or source cores, so line art and folds do not change the gain.

### 1. Source detection

Find local peaks in the downsampled luminance `Y`:

```python
prom = Y - gauss(Y, max(4, min(h,w)//18))
cand = (prom > 0.030) & (Y >= max(p97, 0.45)) & (Y == max_filter(Y, ...))
```

Sort by `Y`, non-maximum suppress (radius `max(3, min//40)`), keep at most 12 sources; record position, radius, intensity and colour. Suns, lamps and water sparkle appear here; bright edges and halftone dots can produce spurious sources.

### 2. Diffuse and beams

```python
diffuse = Σ_k w_k * gauss(Y, base*2**k)      # 4 scales
rays    = max recurrence, 8 dirs × 40 steps   # F = max(F, 0.88*shift(F)*τ)
field   = 0.68*diffuse + 0.32*rays
field   = field*exp(-1.1*depth) + 0.06*(1-atten)*p90(Y)
field  *= 0.25 + 0.75*Y                      # less light in shadows
```

Normalise to p99.5 into `irradiance`; `depth` is a proxy from vertical position and local contrast, and `ao` comes from a small-radius guided filter over a large-radius Gaussian.

### 3. Illumination test

```python
illum = guided_filter(Y, gauss(Y, r), r//2)
lit   = smoothstep(p38, p99, illum)          # lit=0 when span<=0.015
spark = smoothstep(1.45, 2.90, Y/(gauss(Y,25)+1e-3))
lit  *= 1 - 0.55*smoothstep(0.35,0.85,gauss(lit, min//8))*(1-0.7*spark)
irr   = smoothstep(0.35, 0.85, clip(irradiance,0,1))
amb   = 0.10*env  only when irradiance.max()>1e-6
white = smoothstep(0.92, 1.0, Y)
emis  = 0.78*lit + 0.45*irr + 0.45*spark + 0.18*white + amb
```

Two low-frequency terms follow: `0.10` large-radius bounce (diffuse) and `0.30` multi-scale glow (diffraction), then a small-radius halo mix.

### 4. q and automatic peak

```python
q_base = (1-exp(-emis/p*1.6)) / (1-exp(-1.6))    # p = p99.9
q      = clip(q_base + 0.35*spark + 0.30*rays, 0, 1)
```

Ordinary illumination is not compressed; only `spark` and `rays` receive extra gain. The peak is derived from the median luminance and source coverage:

```python
t = clip(p50/0.60, 0, 1); cover = clip(source_pct/12, 0, 1)
gmax = (2.2 - 0.6*t) * 0.70 * (1 - 0.10*cover)
peak = 203 * 2**gmax
```

Passing `--peak-nits N` switches to `gmax = log2(N/203)`.

### 5. Per-channel and peak clamp

```python
lum  = max(0.2126R + 0.7152G + 0.0722B, 1e-4)
tint = clip((L_c / lum) ** 0.35, 0.85, 1.15)
w_c  = tint * clip(clip(light_color, 0.25, 4) ** 0.6, 0.80, 1.25)
w_c /= BT.709 luma(w_c)
expo = gmax * q * w_c
expo *= min(1, gmax / max(expo))             # no channel exceeds gmax
```

### 6. Gain-map quantisation

The map is written in two passes: per-tile `expo_max` per channel, then `code = expo / expo_max * 255 + triangular dither`. Dither is applied before quantisation, breaking up Mach bands in large gradients.

## Install

```bash
pip install -e .
# or
pip install -r requirements.txt
```

Requires `numpy`, `pillow`, `pillow-heif`; GPU acceleration needs `wgpu` (`pip install -e .[gpu]`) and otherwise falls back to the CPU; AVIF needs `ffmpeg` with libaom-av1. 24-bit JXL needs `cjxl` 0.13+ (libjxl) on `PATH`, or `HDRGAINMAP_CJXL` / `HDRGAINMAP_JXLINFO`. Missing cjxl fails only the `jxl` entry. Python 3.10+.

## Usage

### Common commands

```bash
# default: all six formats, quality 100, DPI from the source
python -m hdrgainmap photo.png -o out

# only 24-bit JXL
python -m hdrgainmap photo.png -o out -f jxl

# batch
python -m hdrgainmap a.png b.jpg c.webp -o out --quiet

# lossless master plus the most compatible HEIC
python -m hdrgainmap photo.png -o out -f png,heic10

# quality 90 for lossy formats, with validation
python -m hdrgainmap photo.png -o out -q 90 --validate

# flatten transparency onto white
python -m hdrgainmap logo.png -o out --alpha-bg white

# pin the peak to 1600 nits (default: auto)
python -m hdrgainmap photo.png -o out --peak-nits 1600

# machine-readable output
python -m hdrgainmap photo.png -o out --json --validate
```

### Output names

With input stem `{stem}`:

| Output            | File name                                                              |
| ----------------- | ---------------------------------------------------------------------- |
| Ultra HDR JPEG    | `{stem}_ultrahdr.jpeg`                                                 |
| 16-bit PNG        | `{stem}_hdr16_pq.png`                                                  |
| 10-bit HEIC       | `{stem}_hdr10_pq.heic`                                                 |
| 12-bit HEIC       | `{stem}_hdr12_pq.heic`                                                 |
| 12-bit AVIF       | `{stem}_hdr12_pq.avif`                                                 |
| 24-bit JXL        | `{stem}_hdr24_pq.jxl`                                                  |
| debug (`--debug`) | `{stem}_emis.png`, `{stem}_gainmap.png`, `{stem}_gainmap_embedded.png` |

### Exit codes and batching

* `0`: everything succeeded; with `--validate` the checks must also pass;
* `1`: at least one file or format failed, or validation failed; JSON reports `ok=false` and `errors`;
* `2`: bad command line (argparse).

Files are processed in the order given; one failure does not stop the rest. `--quiet` prints errors only. `--json` emits one object for a single input and `{"results": [...], "ok": ...}` for several.

### Options

| Option          | Meaning                                                         |
| --------------- | --------------------------------------------------------------- |
| `-o, --outdir`  | output directory, default `out`                                 |
| `-f, --formats` | comma-separated: `jpeg` `png` `heic10` `heic12` `avif` `jxl`    |
| `-q, --quality` | lossy quality 50–100, default 100                               |
| `--dpi`         | output DPI, default from the source                             |
| `--peak-nits`   | PQ target peak, 100–10000, default auto (derived from image)    |
| `--alpha-bg`    | flatten transparency onto `black` (default) or `white`          |
| `--validate`    | validate every output, exit 1 on failure                        |
| `--debug`       | also write `_emis.png`, `_gainmap.png`, `_gainmap_embedded.png` |
| `-j, --jobs`    | parallel format encodes, default 4                              |
| `--gpu`         | `auto` (default) / `on` / `off`: WebGPU for PQ encoding and the element-wise q chain (source analysis stays on the CPU) |
| `--quiet`       | no progress output                                              |
| `--json`        | JSON with paths, stats and validation reports                   |
| `--version`     | print version                                                   |

Scope: `-q` affects JPEG/HEIC/AVIF only (PNG and JXL are always lossless); `--dpi` is written to every output, JXL included (container `Exif` box); `--alpha-bg` only matters for sources with alpha; `--peak-nits` changes `gmax`, the peak of all six outputs and `stats.peak_nits_target`. `-j` encodes several formats at once (JXL and AVIF are subprocesses, the PNG filter is parallel by block); `--gpu off` forces the CPU path for PQ encoding and the element-wise q chain; `--transfer` and `--gain-fullres` were removed: transfer is always PQ and the gain map is always full-resolution.

The three debug images differ: `_emis.png` is the q field (gain weights in 0..1, not the final gain); `_gainmap.png` is a log2-normalised view of the scalar gain; `_gainmap_embedded.png` is the RGB map actually embedded in the JPEG (with dither).

## Python API

```python
from hdrgainmap import build

res = build(
    "photo.png",
    "out",
    formats=("jpeg", "png", "heic12", "jxl"),
    quality=100,
    peak_nits=None,     # None = auto; or 100–10000
    alpha_bg=(0, 0, 0),
    log=print,
)
print(res["files"]["heic12"])
print(res["stats"]["peak_nits"], res["stats"]["gmax_channels"])
```

`build()` returns (values vary by image):

```python
{
  "src": "photo.png", "dpi": 240.0, "gmax": 1.478,
  "gmax_meta": 1.478, "gmax_channels": [1.478, 1.478, 1.478],
  "peak_nits_target": 565.5,
  "files": {"jpeg": "...", "png": "...", "heic12": "..."},
  "errors": {},
  "stats": {"gain_mean": 1.3222, "gain_max": 2.7856, "untouched_pct": 37.666,
            "gt2x_pct": 13.334, "peak_nits": 563.58, "peak_nits_target": 565.5,
            "base_reused": True},
  "timings": {"load": 0.04, "gain": 2.17, "hdr": 0.03, "gainmap": 0.13,
              "png": 0.71, "heic10": 0.77, "heic12": 2.34, "avif": 2.63,
              "jxl": 1.27, "total": 5.01},
  "ok": True,
}
```

Key fields:

* `gmax`: scalar maximum gain (stats and debug); `gmax_channels`: per-channel maxima; `gmax_meta`: the single-channel fallback written to XMP;
* `files`: successful paths; `errors`: per-format exceptions, other formats continue;
* `stats.gain_mean / gain_max`: scalar gain mean/peak;
* `stats.untouched_pct`: share of pixels with `gain < 1.02`;
* `stats.gt2x_pct`: share above 2×;
* `stats.peak_nits`: absolute peak luminance of the HDR linear image;
* `stats.base_reused`: whether the source JPEG was reused as the SDR base;
* `timings`: seconds per stage, `total` overall; `ok`: no format failed.

Individual modules:

```python
from hdrgainmap import gainmap, light, color, png16, heic10, avif

rgb, im, meta = gainmap.prepare_image("photo.png")   # orientation/alpha/ICC normalised
y = gainmap.luma(rgb)
scene = light.analyze(rgb, y)                        # irradiance/AO/depth/light colour/rays
cfg = gainmap.adapt_params(rgb, y=y, scene=scene, peak_nits=None)
_, q = gainmap.emissive(rgb, cfg, y=y, scene=scene)
weights = gainmap.channel_weights(rgb, y=y, scene=scene)
gain = gainmap.gain_of(gainmap.finalize(q), cfg["gmax"])
```

For 16-bit PQ codes, use the pipeline's per-channel, tiled path:

```python
from hdrgainmap.pipeline import _hdr_code

q16 = _hdr_code(rgb, q, cfg["gmax"], weights, tile_rows=2048)
```

24-bit JXL skips `q16`: write a PFM of float32 codes, then hand it to cjxl:

```python
from pathlib import Path
from hdrgainmap import jxl, pipeline

pfm = Path("tmp.pfm")
pipeline._write_pfm(rgb, q, cfg["gmax"], weights, pfm)
jxl.encode(pfm, "out.jxl")      # --override_bitdepth=24 -d 0
pfm.unlink()
```

## Colour and containers

* **Source pixels are interpreted as sRGB**; embedded ICC profiles are converted to sRGB (Display-P3, Adobe RGB, CMYK, LAB), falling back to the original on failure. EXIF orientation is applied first; alpha is flattened per `--alpha-bg`.
* Gain is applied **per channel** in linear light, then converted to **BT.2020** and encoded with **PQ** (SDR white = 203 nits). One path for all formats.
* **PNG** writes `cICP = (9, 16, 0, 1)` (BT.2020 / PQ / RGB matrix / full range), plus `mDCV` (BT.2020, D65, actual content peak and 0.005 nits) and `cLLI` (MaxCLL = MaxFALL = actual peak). `matrix=0` is correct for RGB.
* **HEIC** writes `nclx = (9, 16, 9)`; **matrix must be 9** (BT.2020 NCL). Left at 6 (BT.601), some decoders apply the wrong inverse matrix and colours shift.
* **AVIF**'s ffmpeg muxer writes no colour tags (2/2), so the seven `nclx` bytes are patched after encoding; DPI is added as an Exif item. 12-bit 4:4:4 falls back to 12/420 → 10/444 → 10/420.
* **JXL** is fixed at 24-bit, PQ, BT.2020 (`Rec2100PQ`). cjxl does not read PNG's PQ tag, so codes travel as float32 in a PFM and are encoded with `--override_bitdepth=24 -d 0`, avoiding fake depth from a 16-bit left shift. DPI rides in the container `Exif` box (`-x exif=`, TIFF without the `Exif\0\0` prefix) with `--compress_boxes` off so it stays readable.
* **DPI**: PNG uses `pHYs`; HEIC borrows EXIF 282/283/296; AVIF adds an Exif item.

### Ultra HDR: one JPEG, two pictures

Ultra HDR is not HDR samples stuffed into JPEG. It is **an SDR base image plus an 8-bit gain map**, tied together by **MPF** (CIPA DC-007). The base is a complete SDR image; the map stores each pixel's log2 ratio, and decoders interpolate it by display headroom before multiplying.

The output is Ultra HDR 1.1: XMP `hdrgm` and ISO 21496-1 are written together, and 1.1 is backward compatible with 1.0.

Gain-map conventions:

* 8-bit **RGB** JPEG, `q=100`, `optimize`, `subsampling=0`;
* **full resolution** `w × h`;
* value = `expo_c / expo_max,c` scaled to 8 bits, with ±1 LSB triangular dither applied before quantisation;
* `GainMapMin = 0`, `GainMapMax = max(gmax_channels)` (XMP fallback), `Gamma = 1`, `OffsetSDR = OffsetHDR = 1/64`, `BaseRenditionIsHDR = False`.

#### Container and metadata

Both pictures are complete JPEGs. The primary is ordered **ICC → EXIF → ISO stub → MPF → XMP**; the gain map carries **XMP → ISO (141 bytes)**. The MPF TIFF directory has two entries: primary attribute `0x00030000`, gain-map attribute `0`, with the gain-map offset relative to the MPF TIFF header.

`hdrgm` uses **element** form, never attribute form: attribute form makes highlights go black on some Honor / Android 16 devices.

#### Two metadata sets: XMP and ISO 21496-1

* **XMP `hdrgm`**: the original Ultra HDR carrier, decimal fixed point with eight decimals. It has only a single-channel `GainMapMax` and serves as the legacy fallback.
* **ISO 21496-1 APP2**: a 4-byte version stub in the primary, and the full **141-byte** three-channel payload in the gain map — `flags = 0xC0` (bit 7 three channels, bit 6 use base colour space), base/alternate headroom, then five rationals per channel (min / max / gamma / base offset / alternate offset). Big-endian, denominator `1e8`.
* Both are always written and must agree; `validate` cross-checks them.

> ISO requires big-endian: `0.89387586` read little-endian becomes about `75`, which turns highlights black. The writer emits big-endian and the validator checks it byte by byte.

#### Decoding

```text
log2_gain_c = GainMapMax_c * (pixel_c / 255)
HDR_c       = (SDR_c + OffsetSDR) * 2 ** log2_gain_c - OffsetHDR
```

`pixel_c` is channel c of the gain map. Headroom-aware decoders first interpolate `log2_gain` between `[HDRCapacityMin, HDRCapacityMax]` from `log2(max_display_boost)`, so the same file looks different on a 400-nit and a 1000-nit panel.

## Quality and performance

Quality-first defaults:

* JPEG quality 100, 4:4:4, including the gain map at full resolution;
* HEIC / AVIF quality 100 (AVIF `crf = (100-q)*0.63`, so 100 → crf 0);
* AVIF prefers 4:4:4 — 4:2:0 smears coloured highlights on line art;
* HEIC is forced to 4:4:4 as well (`enc_params={"chroma": "444"}`, HEVC Rext), about +15% in size;
* PNG lossless, zlib level 9, with `mDCV`/`cLLI`;
* JXL 24-bit lossless (`-d 0 -e 7 --override_bitdepth=24`).

Measured (6-core CPU):

* **1600×669 example** (GPU, six formats): 5.0 s end to end — gain 2.17 s, gain map 0.13 s, encoders overlapping; Ultra HDR 1.01 MB, PNG 4.07 MB, HEIC 0.40 MB, AVIF 1.74 MB, JXL 5.82 MB; peak 564 nits (auto limit 566), per-channel gmax 1.478;
* **GPU + 4-way**: the same image (target 1200) finishes in 4.59 s and all six formats pass validation;
* **Reconstruction**: gains decoded from the Ultra HDR JPEG versus the PNG master show 1.35% median relative error and 4.94% p95;
* **earlier (0.3) 70 MP measurements** (order of magnitude only; the lighting model has been rewritten): 17.8 MP Ultra HDR alone ≈ 45 s; 70.2 MP five formats ≈ 7.5 min; 70.2 MP JXL ≈ 232 s / 273 MB with an ≈ 840 MB temporary PFM.

HDR intermediates are encoded in `tile_rows=2048` bands so a full float32 frame never has to be resident; every output is written atomically (temp file + `os.replace`). At hundreds of megapixels PNG reaches hundreds of MB — plan memory accordingly.

## Validation

```bash
python -m hdrgainmap.validate out/x_hdr16_pq.png out/x_hdr10_pq.heic out/x_hdr12_pq.heic out/x_hdr12_pq.avif out/x_hdr24_pq.jxl
```

* **PNG**: IHDR 16-bit RGB, `cICP` 9/16, `mDCV` 24 bytes, `cLLI` 8 bytes, pHYs, zlib length and filter bytes, decodability;
* **HEIC**: 10/12-bit, `nclx` primaries=9, transfer 16, **matrix=9**, code-value clipping;
* **AVIF**: major brand, `nclx`, `pixi` depth, decodability;
* **Ultra HDR**: two MPF entries, `hdrgm`, decodable gain map; ISO field-by-field (stub, 141-byte payload, agreement with XMP);
* **JXL**: signature, `jxlinfo` reports 24-bit, transfer PQ, primaries Rec.2100; without jxlinfo it degrades to a signature check with a warning.

## Tests

```bash
python -m pytest              # 33 passed; cjxl-dependent cases skip without it
python tests/test_roundtrip.py  # standalone script also works
```

Coverage: PQ round-trip, automatic and explicit peak, q semantics (a flat image is all zeros), a dark-background emitter reaching the peak, mDCV tracking the content peak, all six formats, 24-bit JXL depth/colour, both PNG decode paths, `cICP`/`mDCV`/`cLLI`, quality affecting size, EXIF orientation, alpha flattening, ICC→sRGB, tiled HDR consistency, CPU/GPU agreement of per-channel weights and the peak clamp, atomic writes, JPEG base reuse, API validation, RGB full-resolution debug map, ISO three-channel layout, and Ultra HDR reconstruction versus PNG. 33 tests.

## Known limitations

* **12-bit HEIC is niche**: the Windows HEVC extension only ships Main10; Main12 fails with `0xC00D3E8C`; 4:4:4 also uses the Rext profile, which fewer hardware decoders cover, so a third-party decoder is needed.
* **12-bit AVIF**: Chromium and Firefox software-decode it; Windows Photos needs the AV1 extension.
* **PQ in an SDR pipeline looks grey** by construction: SDR white (203 nits) is only \~0.58 of the signal.
* **HEIF has no DPI field**: DPI lives in EXIF; WIC honours it, some third-party apps do not.
* **HEIC/AVIF SDR fallback is viewer-dependent**: there is only one HDR image, no separate SDR base; some Android 16 devices raise PQ codes globally, making the SDR view look overexposed while HDR is fine.
* **XMP-only decoders lose per-channel gain**: XMP stores a single maximum; the per-channel split exists only in the ISO payload.
* **Heuristic limits**: bright edges and halftone dots can become false sources; many glints can fill all 12 slots and push the real key light out of the top 4; noise in very dark images can be mistaken for highlights; very large flat bright areas can be suppressed too much; `depth` is a luminance proxy, not a real Z; there is no multiple bounce, so metal and glass are only approximated.
* **AVIF output is plain HDR AVIF**, not a gain-map tmap container; SDR fallback is the viewer's job.
* **24-bit JXL support is thin**: recent Chrome/Firefox decode it; Windows Photos and Explorer may not; DPI lives in the container `Exif` box, so only Exif-aware tools show it.
* **GPU covers PQ and q assembly**: the smoothstep/affine/multiply chain in `gpufield.emissive` and PQ encoding run on the GPU, with 8-bit gain maps byte-identical and 16-bit codes differing by at most 1 LSB; `light.analyze` (source detection, direct light, screen-space marching on a 640 px long edge) always runs on the CPU because it needs percentiles and per-source loops.

## Technical documentation

Standards, theory and container byte layouts live under [docs/](docs/README.md), thirteen documents:

| #  | Document                                                        | Contents                                                      |
| -- | --------------------------------------------------------------- | ------------------------------------------------------------- |
| 01 | [HDR vs SDR: definitions and standards](docs/01-hdr-and-sdr.md) | three meanings of dynamic range, standards, 203 nits          |
| 02 | [PQ and luminance](docs/02-pq-and-brightness.md)                | ST 2084, code-value tables, bit depth                         |
| 03 | [Gamut, depth and colour](docs/03-color-gamut-and-depth.md)     | BT.2020, matrices, dither, ICC vs CICP                        |
| 04 | [How gain maps work](docs/04-gain-map.md)                       | ratios, log2, headroom, per-channel, ISO                      |
| 05 | [JPEG and Ultra HDR](docs/05-jpeg-ultra-hdr.md)                 | MPF, XMP, ISO 21496-1, compatibility                          |
| 06 | [PNG](docs/06-png.md)                                           | chunks, filters, cICP/mDCV/cLLI, 16-bit                       |
| 07 | [HEIC](docs/07-heic.md)                                         | HEIF boxes, HEVC Main10/12, nclx                              |
| 08 | [AVIF](docs/08-avif.md)                                         | AV1, 12-bit 4:4:4, byte patching                              |
| 09 | [JPEG XL](docs/09-jpeg-xl.md)                                   | 24-bit, PFM, cjxl                                             |
| 10 | [Light and rendering](docs/10-light-and-rendering.md)           | propagation, reflection, ray tracing, GI, AO, model overview  |
| 11 | [Spatial perspective](docs/11-perspective.md)                   | linear/aerial perspective, depth cues                         |
| 12 | [Glossary](docs/12-glossary.md)                                 | bilingual terms, symbols, units                               |
| 13 | [Light simulation](docs/13-light-simulation.md)                 | sources, diffuse, beams, AO, q, auto peak, absolute nits |

Citations sit where they are used (`[[n]](#rn)` → sources at the end of each document); there is no separate bibliography page. Version history lives in [CHANGELOG.md](CHANGELOG.md).

## Layout

```
hdr-gainmap/
├─ hdrgainmap/
│  ├─ color.py      colour spaces and transfer functions (sRGB / PQ / BT.2020)
│  ├─ gainmap.py    input normalisation, q assembly, per-channel weights, gain
│  ├─ light.py      lighting model (sources, diffuse, beams, AO, depth)
│  ├─ png16.py      16-bit PQ PNG codec (cICP / mDCV / cLLI)
│  ├─ heic10.py     10/12-bit HEIC codec (nclx 9/16/9)
│  ├─ avif.py       12-bit AVIF codec (ffmpeg/libaom, nclx and Exif DPI patching)
│  ├─ jxl.py        24-bit JPEG XL (PFM → cjxl)
│  ├─ ultrahdr.py   Ultra HDR mux/parse (MPF + XMP + three-channel ISO)
│  ├─ gpufield.py   WebGPU element-wise field (smoothstep/affine/multiply chain)
│  ├─ gpu.py        WebGPU PQ encoding and expo clamp
│  ├─ lut.py        sRGB/PQ/BT.2020/exp2/tint lookup tables
│  ├─ validate.py   output validation
│  ├─ pipeline.py   end-to-end build
│  └─ cli.py        command line
├─ tests/
│  ├─ test_roundtrip.py
│  └─ test_units.py
├─ docs/            technical documentation 01–13 (Chinese) + images/ example images
├─ CHANGELOG.md     version history
├─ pyproject.toml
├─ LICENSE          MIT
└─ _archive/        historical snapshots and experiments
```

## Licence and third parties

This project is released under the MIT License; see [LICENSE](LICENSE). There is no separate notices file — the complete list follows.

**Runtime dependencies**

| Component   | Licence      | Notes                                                                                        |
| ----------- | ------------ | -------------------------------------------------------------------------------------------- |
| NumPy       | BSD-3-Clause | arrays and filtering                                                                         |
| Pillow      | MIT-CMU      | image I/O, ICC conversion                                                                    |
| pillow-heif | BSD-3-Clause | HEIF/HEIC; the wheel bundles libheif LGPL-3.0, x265 GPL-2.0/commercial and libde265 LGPL-3.0 |

**External tools** (not bundled; invoked via `subprocess` at runtime)

| Tool          | Licence                            | Use                     |
| ------------- | ---------------------------------- | ----------------------- |
| FFmpeg        | GPL build locally (GPL components) | AVIF muxing, PNG decode |
| libaom        | BSD-style                          | AV1 encoding            |
| SVT-AV1       | BSD-3-Clause Clear                 | AV1 fallback            |
| x264 / x265   | GPL-2.0                            | indirectly via libheif  |
| libjxl / cjxl | BSD-3-Clause                       | JPEG XL encoding        |

The project itself stays MIT. Redistributing a GPL build of ffmpeg or an x265-bearing wheel requires GPLv3/LGPL-3.0 licence texts and corresponding sources. No extra licence purchase is needed for the current usage; an x265 commercial licence only matters for closed-source distribution that cannot accept the GPL. The repository contains no third-party images; the examples were generated from a user-provided source, so confirm your rights before redistributing them.

**Language / 语言**：**English** (current) · [简体中文](README.md)
