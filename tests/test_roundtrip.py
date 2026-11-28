"""自测：合成一张小图，跑通全部格式并做往返与合规校验。

既可用 pytest 跑，也可以直接 `python tests/test_roundtrip.py`（不需要外部素材）。
"""
from __future__ import annotations

import struct
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdrgainmap import avif, color, gainmap, heic10, jxl, png16, ultrahdr, validate  # noqa: E402
from hdrgainmap.pipeline import FORMATS, build                               # noqa: E402


def make_source(path: Path, bright: bool = False) -> None:
    """256x128 暗底 + 一个高光点 + 一点渐变，模拟"平涂 + 发光体"。"""
    w, h = 256, 128
    yy, xx = np.mgrid[0:h, 0:w]
    base = 0.10 + 0.25 * (xx / w)
    img = np.dstack([base * 0.6, base * 0.8, base * 1.0])
    glow = np.exp(-(((xx - 190) ** 2 + (yy - 40) ** 2) / (2 * 9.0 ** 2)))
    img += glow[..., None] * np.array([1.0, 0.95, 0.8])
    if bright:
        img[:, w // 3:] = 0.98
    Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8)).save(path)


def test_pq_roundtrip() -> None:
    """PQ 编解码必须互为逆运算（曾因漏掉 1/m2 次幂导致整幅变黑）。"""
    v = np.array([1.0, 10.0, 100.0, 203.0, 1000.0, 4000.0], dtype=np.float32)
    r = color.pq_eotf(color.pq_oetf(v))
    assert np.allclose(r, v, rtol=1e-4), (v, r)


def test_adaptive_params() -> None:
    """峰值目标决定 gmax；无光场景 gmax 不随中位亮度漂移。"""
    import math

    dark = np.zeros((64, 64, 3), np.float32)
    dark[20:40, 20:40] = 0.98                    # 暗底 + 一小块高光
    bright = np.full((64, 64, 3), 0.85, np.float32)   # 整片都亮，但没有光源
    a = gainmap.adapt_params(dark)
    b = gainmap.adapt_params(bright)
    # 不传峰值：按画面自动；暗图（中位低）比整片亮的图 gmax 更高
    assert 1.0 < b["gmax"] < a["gmax"] < 1.8, (a["gmax"], b["gmax"])
    assert abs(a["peak_nits"] - 203.0 * 2 ** a["gmax"]) < 0.2
    assert a["sdr_white"] == 203.0
    c = gainmap.adapt_params(dark, peak_nits=1000.0)
    assert abs(c["gmax"] - math.log2(1000.0 / 203.0)) < 0.02
    assert c["peak_nits"] == 1000.0
    _, ea = gainmap.emissive(dark, a)
    _, eb = gainmap.emissive(bright, b)
    qa = gainmap.finalize(ea)
    qb = gainmap.finalize(eb)
    assert float(qa.max()) > 0.99, float(qa.max())
    assert float(qb.max()) < 1e-6, float(qb.max())


def test_build_all_formats(tmp_path: Path) -> None:
    """全部格式：产物齐全、校验通过、增益只落在光点上。"""
    src = tmp_path / "src.png"
    make_source(src)
    formats = tuple(f for f in FORMATS
                    if (f != "avif" or avif.available())
                    and (f != "jxl" or jxl.available()))
    res = build(src, tmp_path / "out", formats=formats)

    files = res["files"]
    assert set(files) == set(formats), (files, res["errors"])
    assert res["ok"] and not res["errors"], res["errors"]

    for kind, path in files.items():
        rep = validate.validate_file(path)
        assert rep.ok, f"{kind}\n" + rep.format()

    # Ultra HDR：MPF 两条 + 主图 XMP + 增益图 XMP/ISO
    jblob = Path(files["jpeg"]).read_bytes()
    jrep = validate.validate_file(files["jpeg"])
    assert jrep.kind == "ultrahdr", jrep.format()
    info = ultrahdr.parse(jblob)
    assert len(info["entries"]) == 2, info
    assert info["entries"][0]["attr"] & 0x0FFFFFFF == 0x030000
    assert info["entries"][1]["size"] == info["gain_len"]
    assert jblob[info["gain_offset"]:info["gain_offset"] + 2] == b"\xff\xd8"
    assert info["hdrgm"]["Version"] == "1.0", info["hdrgm"]
    assert jblob.find(b"MPF\x00") < jblob.find(b"\xff\xda"), "元数据被插进了扫描数据"
    assert res["stats"]["base_reused"] is False       # PNG 源不复用字节

    # PNG：16bit、cICP 9/16/0/1，两条解码路径逐像素一致
    png = Path(files["png"]).read_bytes()
    slow = png16.decode(png, fast=False)
    fast = png16.decode(png, fast=True)
    assert slow.dtype == np.dtype(">u2") and slow.shape[2] == 3, slow.shape
    assert np.array_equal(slow, fast), "ffmpeg 与 NumPy 解码结果不一致"

    # HEIC 10 / 12：位深、BT.2020 + PQ、矩阵系数必须是 9
    for kind, bits in (("heic10", 10), ("heic12", 12)):
        arr, meta = heic10.decode(Path(files[kind]).read_bytes())
        nclx = {k: getattr(v, "value", v) for k, v in meta["nclx"].items()}
        assert meta["bit_depth"] == bits, meta
        assert meta["chroma"] == 444, meta          # 4:4:4：Rext profile，不降采样
        assert nclx["transfer_characteristics"] == 16, nclx
        assert nclx["color_primaries"] == 9, nclx
        assert nclx["matrix_coefficients"] == 9, nclx
        assert arr.max() > 0

    # AVIF：12bit 4:4:4 + BT.2020/PQ（ffmpeg 不可用时 build 已跳过该格式）
    if "avif" in files:
        ab = Path(files["avif"]).read_bytes()
        nclx = avif.read_nclx(ab)
        assert nclx["primaries"] == 9 and nclx["transfer"] == 16 and nclx["matrix"] == 9, nclx
        assert max(avif.pixi_bits(ab)) == 12, avif.pixi_bits(ab)
        assert avif.decode(ab).shape[:2] == (128, 256)
        print("AVIF 12bit OK", len(ab), "B")

    # 二次元风格：整体抬底、峰值自动、只有少量星光/涟漪超过 2×
    assert res["stats"]["gain_mean"] < 2.0, res["stats"]
    assert res["stats"]["gain_max"] > 1.5, res["stats"]
    assert res["stats"]["gt2x_pct"] < 25.0, res["stats"]
    assert res["stats"]["peak_nits"] > 300, res["stats"]
    assert res["timings"]["total"] > 0


def test_png_cicp_pq(tmp_path: Path) -> None:
    """PNG 必须写 cICP(9,16,0,1) + mDCV + cLLI，缺了播放器按 sRGB 显示。"""
    src = tmp_path / "src.png"
    make_source(src)
    res = build(src, tmp_path / "pq", formats=("png",))
    assert res["ok"], res["errors"]
    blob = Path(res["files"]["png"]).read_bytes()
    idx = blob.find(b"cICP")
    assert idx > 0 and blob[idx + 4:idx + 8] == bytes([9, 16, 0, 1])
    assert blob.find(b"mDCV") > 0 and blob.find(b"cLLI") > 0
    assert validate.validate_file(res["files"]["png"]).ok


def test_png_mdcv_tracks_peak() -> None:
    """mDCV 的母版峰值应跟随 peak_nits，而不是固定 1000。"""
    q = np.full((8, 8, 3), 30000, dtype=np.uint16)
    blob = png16.encode(q, peak_nits=1600.0)
    idx = blob.find(b"mDCV")
    assert idx > 0
    master_max = struct.unpack(">I", blob[idx + 4 + 16:idx + 4 + 20])[0]
    assert abs(master_max * 1e-4 - 1600.0) < 0.01


def test_quality_control(tmp_path: Path) -> None:
    """质量参数可控：q60 的体积应明显小于 q100。"""
    src = tmp_path / "src.png"
    make_source(src)
    small = build(src, tmp_path / "q60", formats=("heic10",), quality=60)
    big = build(src, tmp_path / "q100", formats=("heic10",), quality=100)
    assert (Path(small["files"]["heic10"]).stat().st_size
            < Path(big["files"]["heic10"]).stat().st_size)


def test_jxl_24bit(tmp_path: Path) -> None:
    """24bit JXL 必须是真 24bit（不是 16bit 重标），且色彩编码为 Rec.2100 PQ。"""
    if not jxl.available():
        pytest.skip("cjxl 不可用（设 HDRGAINMAP_CJXL 或放入 PATH）")
    src = tmp_path / "src.png"
    make_source(src)
    res = build(src, tmp_path / "jxl", formats=("jxl",), dpi=240)
    assert res["ok"], res["errors"]
    path = Path(res["files"]["jxl"])
    assert path.stat().st_size > 0
    rep = validate.validate_file(str(path))
    assert rep.ok, rep.format()
    assert rep.info.get("bits") == 24, rep.info
    assert str(rep.info.get("transfer", "")).upper().startswith("PQ"), rep.info
    assert rep.info.get("dpi") == 240.0, rep.info          # 写在容器的 Exif box
    assert not any("Exif DPI" in w for w in rep.warnings), rep.warnings


def test_avif_12bit_roundtrip_fidelity() -> None:
    """AVIF 链路除 RGB↔YUV 转换外应无损：12bit 码值差不超过 2 个 LSB。"""
    h, w = 96, 128
    ramp = (np.linspace(0.0, 1.0, w, dtype=np.float32) ** 1.6 * 65535.0).astype(np.uint16)
    q16 = np.repeat(np.repeat(ramp[None, :], h, 0)[..., None], 3, axis=2).copy()
    q16[20:40, 30:60] = np.array([65535, 20000, 5000], np.uint16)
    try:
        blob, bits = avif.encode(q16, quality=100)
    except RuntimeError as exc:      # 没有 libaom 封装时跳过，不当失败
        pytest.skip(f"AVIF 编码器不可用：{exc}")
    if bits != 12:
        pytest.skip(f"本机回退到 {bits}bit，无法验证 12bit 精度")
    dec = avif.decode(blob)
    assert dec.shape == q16.shape
    diff = np.abs((dec.astype(np.int32) >> 4) - (q16.astype(np.int32) >> 4))
    assert int(diff.max()) <= 2, int(diff.max())


def main() -> int:
    test_pq_roundtrip()
    test_adaptive_params()
    test_avif_12bit_roundtrip_fidelity()
    with tempfile.TemporaryDirectory() as tmp:
        test_build_all_formats(Path(tmp))
        test_quality_control(Path(tmp))
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
