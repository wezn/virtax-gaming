# HDR signal checks on a host desktop

**The launcher streams SDR.** The desktop draws 8-bit RGB and the X11
capture supplies BGR0. The normal 10-bit AV1 option can reduce rounding
in the encoder. It cannot recover highlights or wider colour from this
source. The following experiment starts with generated 10-bit PQ pixels,
bypassing desktop capture. It makes no changes to the player.

## Repeat the experiment

Use the [desktop probe setup](DESKTOP-VIDEO.md#repeat-the-controls) and
the existing shared lock. This probe uses the same idle and load check
inside the lock, a single frame in memory and an isolated Chromium page.
Choose fresh output names. Exit 75 means to yield to other users. Drop
`--vulkan` to test Chromium's default canvas.

```bash
out=$(mktemp -d)
probe_colour() {
    name=$1
    shift
    .venv/bin/python -m tools.launcher.desktop_probe.hdr --lock "$LOCK" \
        --wait 600 --out "$out/$name.json" --vulkan "$@"
}
probe_colour stock
probe_colour control --metadata-control
```

To test static metadata, set `HDR_FFMPEG` to an FFmpeg executable with
`av1_nvenc`, the `-mastering_display` and `-content_light` input options
and a compatible NVIDIA driver. The stock encoder here lacks those input
options. Compare two runs of **the same build**.

```bash
probe_colour plain --ffmpeg "$HDR_FFMPEG"
probe_colour requested --ffmpeg "$HDR_FFMPEG" --metadata
```

The [generator](../../tools/launcher/desktop_probe/hdr.py) packs narrow-range
P010 according to [BT.2100-3](https://www.itu.int/rec/R-REC-BT.2100-3-202502-I/en).
One band spans near-black to 1,000 cd/m², another tests adjacent luma
codes, and a third tests saturated BT.2020 colours and mixtures. FFmpeg
receives the primaries, PQ transfer, non-constant-luminance matrix and range
on input and output. The probe checks the IVF picture with ffprobe, then
sends the same AV1 payload to WebCodecs. It samples patch centres from the
decoded planes before [drawing](../../tools/launcher/desktop_probe/hdr.js)
to a canvas with the player's settings. A browser that cannot expose its
planes may omit those readings. A missing reading is an unknown result.

The control adds two known [AV1 metadata units](https://aomediacodec.github.io/av1-spec/)
**after** encoding, only to this generated picture. The two packet digests
identify exactly what the encoder produced and what the inspectors saw.
The control verifies the inspectors separately from the encoder.

## GB10 results

Measured on Ubuntu ARM64 with Chromium headless shell 161.0.8219.4,
FFmpeg 6.1.1 and a private build of FFmpeg 9.0.3 with nv-codec-headers
n13.0.19.1. No driver or system packages were changed.

| Stage | Observation |
| --- | --- |
| Source | Generated 2560 × 1440 P010 with a 60 fps time base. One frame tests precision. Throughput is unmeasured. |
| Encoded picture | AV1, 10-bit 4:2:0, limited range, BT.2020 primaries, BT.2020 non-constant-luminance matrix and SMPTE ST 2084. |
| Decoded frame | WebCodecs returned I420P10 with the same dimensions and colour description. Each of the 20 sampled neutral luma values and all 30 colour components matched exactly. |
| Static metadata requested | With and without the flags, FFmpeg 9.0.3 produced identical packets. ffprobe found neither mastering display nor content light data. This result applies to this encoder path and build. |
| Metadata control | ffprobe recovered BT.2020 primaries, D65, a minimum of 82/16384 cd/m², a maximum of 1,000 cd/m², MaxCLL 1,000 and MaxFALL 168. The sample values are synthetic. |
| Player-style canvas | Chromium exposed 8-bit sRGB. Ten decoded codes from 508 to 517 produced only three distinct green values. |
| Experimental canvas | A float16 Display P3 canvas still returned three distinct green values in that band. The request for a Rec.2100 PQ canvas raised TypeError. |
| Display | Headless Chromium reported standard dynamic range. The host exposed a 1080p display without an EDID. Physical HDR and panel luminance were unmeasured. |

These are tone-mapped **pixel codes** in the accelerated sRGB canvas.
A black and a near-black patch collapse to the same value. The saturated
red, green and blue patches at 203 cd/m² read back as (235, 0, 0),
(0, 198, 0) and (0, 0, 169). These readings describe this browser's
conversion. They do not measure emitted light or establish accuracy.

| Source cd/m² | 0 | 0.005 | 0.1 | 1 | 10 | 100 | 203 | 400 | 600 | 1,000 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Decoded Y | 64 | 77 | 119 | 195 | 327 | 509 | 573 | 636 | 674 | 723 |
| sRGB green | 0 | 0 | 1 | 8 | 43 | 135 | 187 | 223 | 238 | 254 |

## What remains before enabling HDR

Verify a real high-precision game render and capture with the game's
colour description and metadata. Follow those values through the encoder,
stream and browser compositor. On a measured HDR display with HDR enabled
in the OS, compare known patches and moving highlights to a reference
using a meter. Check near-black separation, clipping, gamut, paper white
and UI brightness. Repeat on an SDR display with explicit tone mapping
and while moving between displays. Keep the existing SDR route available
when any stage lacks support.
