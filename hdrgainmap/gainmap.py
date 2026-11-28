"""增益图：平滑光场 → q → 分通道增益。

q 由受光/辐照/高光/白色/环境光平滑相加；平坦无光场景 q=0。
gain = 2^(gmax·q)，gmax 由自动峰值或显式 peak_nits 决定。
"""
from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms, ImageOps

from .color import linear_to_srgb, srgb_to_linear

# 4× 放大的插画常常上亿像素，Pillow 会当成"解压炸弹"报警；这里是我们自己的输入，直接放开
Image.MAX_IMAGE_PIXELS = None

PEAK_SCALE = 0.70   # 兼容旧调用；0.4 起不用它算 gmax
GMAX_CAP = 1.45      # 兼容旧调用

_JPEG_SUFFIXES = {".jpg", ".jpeg", ".jpe", ".jfif"}

# 判据的固定部分：阈值与权重由 adapt_params() 按目标峰值/光场覆盖算
BASE_CFG: dict = {
    "pr": 25,          # 峰值检测半径（全分辨率像素）
    "p0": 1.45,        # 镜面/高光阈值：峰值比
    "p1": 2.90,        # 峰值比饱和
    "halo": 0.16,      # 大半径泛光混合
    "hr": 3,
    "gmax": 2.300,     # log2(1000/203)
    "lift": 1.0,
    "area_pen": 0.55,  # 大面积亮区的抑制
    "area_lo": 0.35,
    "area_hi": 0.85,
    "base_lit": 0.78,
    "base_spark": 0.45,
    "base_irr": 0.45,
    "base_amb": 0.10,
    "i0": 0.35,
    "i1": 0.85,
    "base_white": 0.18,
    "base_bounce": 0.10,   # 大半径漫反射扩散
    "base_glow": 0.30,     # 多尺度高光泛光（衍射）
    "peak_nits": 1000.0,
    "sdr_white": 203.0,
}


def _dpi_of(im: Image.Image) -> float:
    """源图 DPI（缺省 96），让输出属性面板与原图一致。"""
    dpi = im.info.get("dpi")
    if isinstance(dpi, (tuple, list)) and dpi and dpi[0]:
        try:
            value = float(dpi[0])
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    return 96.0


def prepare_image(path: str | Path, *, alpha_bg: tuple[int, int, int] = (0, 0, 0),
                  auto_orient: bool = True, convert_icc: bool = True
                  ) -> tuple[np.ndarray, Image.Image, dict]:
    """读图并转 sRGB；返回 (数组, 图像, 元信息)。"""
    src = Path(path)
    im = Image.open(path)
    dpi = _dpi_of(im)
    try:
        orientation = int(im.getexif().get(0x0112, 1) or 1)
    except Exception:                            # noqa: BLE001  坏 EXIF 不该让整张图失败
        orientation = 1
    if auto_orient and orientation != 1:
        im = ImageOps.exif_transpose(im) or im

    # 注意不能只看 "A" in bands：LAB 的 a 轴通道也是 'A'，会被误判成 alpha。
    had_alpha = (im.mode in ("RGBA", "LA", "PA", "RGBa", "La")
                 or (im.mode == "P" and "transparency" in im.info))
    icc = im.info.get("icc_profile")
    icc_converted = False

    def _to_srgb(image: Image.Image) -> Image.Image:
        """有 ICC 且不是 sRGB 时转 sRGB；失败保持原样（宁可偏色，也不要读不出图）。"""
        nonlocal icc_converted
        if not (convert_icc and icc):
            return image
        try:
            src_prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            desc = (ImageCms.getProfileDescription(src_prof) or "").lower()
            if "srgb" in desc:
                return image
            if image.mode not in ("RGB", "CMYK", "LAB"):
                image = image.convert("RGB")
            out = ImageCms.profileToProfile(
                image, src_prof, ImageCms.createProfile("sRGB"),
                outputMode="RGB", renderingIntent=0)
            icc_converted = True
            return out
        except Exception:                        # noqa: BLE001  lcms 缺失/坏 profile
            return image

    if had_alpha or im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, tuple(int(v) for v in alpha_bg))
        bg.paste(im, mask=im.getchannel("A"))
        im = _to_srgb(bg)
    else:
        im = _to_srgb(im)
    if im.mode != "RGB":
        im = im.convert("RGB")

    reusable = (src.suffix.lower() in _JPEG_SUFFIXES and not had_alpha
                and not icc_converted and orientation == 1)
    meta = {
        "dpi": dpi,
        "orientation": orientation,
        "had_alpha": had_alpha,
        "icc_converted": icc_converted,
        "reusable_source": reusable,
    }
    return np.asarray(im, dtype=np.float32) / 255.0, im, meta


def load_rgb(path: str | Path, **kwargs) -> tuple[np.ndarray, Image.Image]:
    """兼容旧接口：读图 → (sRGB 数组, RGB 图)。新代码请用 prepare_image()。"""
    rgb, im, _ = prepare_image(path, **kwargs)
    return rgb, im


def _box(a: np.ndarray, r: int) -> np.ndarray:
    """均值模糊（可分离累加和，边界复制）。float32 足够：17.8MP 误差约 4e-5。"""
    if r < 1:
        return a
    p = np.pad(a, r, mode="edge")
    k = 2 * r + 1

    c = np.cumsum(p, axis=0, dtype=np.float32)
    rows = np.empty((c.shape[0] - k + 1, c.shape[1]), dtype=np.float32)
    rows[0] = c[k - 1] / k
    rows[1:] = (c[k:] - c[:-k]) / k

    c = np.cumsum(rows, axis=1, dtype=np.float32)
    out = np.empty((c.shape[0], c.shape[1] - k + 1), dtype=np.float32)
    out[:, 0] = c[:, k - 1] / k
    out[:, 1:] = (c[:, k:] - c[:, :-k]) / k
    return out


def _gauss(a: np.ndarray, r: int) -> np.ndarray:
    """三次均值模糊 ≈ 高斯（够用且比真高斯快）。"""
    for _ in range(3):
        a = _box(a, r)
    return a


def _smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    """Hermite 平滑阶跃，e0→e1 之间平滑过渡。"""
    if e1 <= e0:
        return (x >= e0).astype(np.float32)
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return (t * t * (3.0 - 2.0 * t)).astype(np.float32)


def luma(rgb: np.ndarray) -> np.ndarray:
    """sRGB → 线性 BT.709 亮度 Y。"""
    lin = srgb_to_linear(rgb)
    return (0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]).astype(np.float32)


def adapt_params(rgb: np.ndarray, y: np.ndarray | None = None,
                 scene=None, *, peak_nits: float | None = None) -> dict:
    """兼容入口，转调 ``light.adapt()``。"""
    from .light import adapt, analyze
    if y is None:
        y = luma(rgb)
    if scene is None:
        scene = analyze(rgb, y)
    return adapt(y, scene, peak_nits=peak_nits)


def emissive(rgb: np.ndarray, cfg: dict,
             y: np.ndarray | None = None, scene=None) -> tuple[np.ndarray, np.ndarray]:
    """返回 (Y, emis)；五项低频判据相加，不用法线/硬阴影。"""
    from .light import analyze, guided_filter

    if y is None:
        y = luma(rgb)
    if scene is None:
        scene = analyze(rgb, y)

    h, w = y.shape

    # 1) 受光：导向滤波后的照度，避免把线稿/纹理当光源
    r_illum = max(8, min(h, w) // 25)
    illum = guided_filter(y, _gauss(y, r_illum), max(1, r_illum // 2), eps=1e-3)
    lo, hi = np.percentile(illum, (38, 99))
    span = float(hi - lo)
    # 平坦画面没有"受光 vs 未受光"的对比，不能拿 1e-3 的窄窗去放大浮点噪声
    lit = (_smoothstep(float(lo), float(hi), illum) if span > 0.015
           else np.zeros_like(y))

    # 2) 高光：局部峰值比，只认真正亮于周围的点
    peak = y / (_gauss(y, int(cfg["pr"])) + 1e-3)
    spark = _smoothstep(cfg["p0"], cfg["p1"], peak)

    # 3) 大面积亮区抑制：整片白墙不因"亮"就整体抬
    r_area = max(8, min(h, w) // 8)
    area = _gauss(lit, r_area)
    penalty = cfg["area_pen"] * _smoothstep(cfg["area_lo"], cfg["area_hi"], area) \
        * (1.0 - 0.7 * spark)
    lit *= 1.0 - penalty

    # 4) 辐照度：光场里的直接光 + 光束，平滑门限
    irr = _smoothstep(cfg["i0"], cfg["i1"], np.clip(scene.irradiance, 0.0, 1.0))

    # 5) 环境光：只在大面积受光时补一点，避免暗部被抬成灰；
    #    没有光源时整幅图必须保持 q=0，不能靠大气光凭空抬底
    r_big = max(12, min(h, w) // 20)
    far = _gauss(y, r_big)
    env = _smoothstep(0.02, 0.45, far) * np.clip(scene.ao, 0.45, 1.0)
    has_light = float(np.max(scene.irradiance)) > 1e-6
    amb = cfg["base_amb"] * env if has_light else np.zeros_like(y)

    # 6) 白色高光：高亮且不是大面积死白
    white = _smoothstep(0.92, 1.0, y) * (1.0 - penalty)

    emis = (cfg["base_lit"] * lit + cfg["base_irr"] * irr
            + cfg["base_spark"] * spark + cfg["base_white"] * white + amb)

    # 7) 扩散：大半径漫反射把明暗过渡拉开，多尺度泛光给强光一点衍射晕
    r_soft = max(6, min(h, w) // 36)
    soft = _gauss(0.55 * lit + 0.45 * irr, r_soft)
    r_glow = max(4, min(h, w) // 60)
    glow = (0.55 * _gauss(spark, r_glow)
            + 0.30 * _gauss(spark, r_glow * 3)
            + 0.15 * _gauss(spark, min(r_glow * 8, max(1, min(h, w) // 4))))
    emis = emis + cfg["base_bounce"] * soft + cfg["base_glow"] * glow

    emis = cfg["halo"] * _gauss(emis, int(cfg["hr"])) + (1.0 - cfg["halo"]) * emis
    return y, np.clip(emis, 0.0, 1.0).astype(np.float32)


def spark_field(y: np.ndarray, pr: int = 25, p0: float = 1.45,
                p1: float = 2.90) -> np.ndarray:
    """局部峰值比 → 星光/涟漪/星芒等"该突出"的硬高光 [0,1]。"""
    peak = y / (_gauss(y, int(pr)) + 1e-3)
    return _smoothstep(float(p0), float(p1), peak).astype(np.float32)


def channel_weights(rgb: np.ndarray, y: np.ndarray | None = None,
                    scene=None) -> np.ndarray:
    """光源颜色 → R/G/B 权重，按 BT.709 亮度归一（白光 = 1,1,1）。"""
    from .light import analyze
    if scene is None:
        if y is None:
            y = luma(rgb)
        scene = analyze(rgb, y)
    lc = np.clip(np.asarray(scene.light_color, dtype=np.float32), 0.25, 4.0)
    w = np.clip(lc ** 0.6, 0.80, 1.25)
    lum = float(0.2126 * w[0] + 0.7152 * w[1] + 0.0722 * w[2])
    return (w / max(lum, 1e-6)).astype(np.float32)


def finalize(emis: np.ndarray, *, mask: np.ndarray | None = None,
             spark: np.ndarray | None = None, rays: np.ndarray | None = None,
             floor: float = 0.0, base_scale: float = 1.0,
             exc_scale: float = 1.0, global_floor: float = 0.0,
             spark_gain: float = 0.35, ray_gain: float = 0.30) -> np.ndarray:
    """普通光照按完整范围还原；spark/rays 额外加增益。"""
    e = np.asarray(emis, dtype=np.float32)
    if spark is None:
        p = float(np.percentile(e, 99.9))
        if p <= 1e-6:
            return np.zeros_like(e)
        q = 1.0 - np.exp(-np.clip(e / p, 0.0, 4.0) * 1.6)
        q /= (1.0 - np.exp(-1.6))
        return _gauss(np.clip(q, 0.0, 1.0).astype(np.float32), 2)

    # 硬高光从普通漫反射里剥出来，避免被 base_scale 压暗
    base = np.clip(e - 0.45 * np.clip(spark, 0.0, 1.0), 0.0, 1.0)
    p = float(np.percentile(base, 99.9))
    if p <= 1e-6:
        qb = np.zeros_like(base)
    else:
        qb = 1.0 - np.exp(-np.clip(base / p, 0.0, 4.0) * 1.6)
        qb = np.clip(qb / (1.0 - np.exp(-1.6)), 0.0, 1.0)

    m = np.ones_like(e) if mask is None else np.clip(mask, 0.0, 1.0)
    has_light = float(np.clip(float(m.max()) * 50.0, 0.0, 1.0))
    q = global_floor * has_light + floor * m + base_scale * qb
    # 普通光照不压缩；只在局部峰值（星光/涟漪）与光束上额外加增益
    q = q + exc_scale * (spark_gain * np.clip(spark, 0.0, 1.0))
    if rays is not None:
        q = q + ray_gain * np.clip(rays, 0.0, 1.0)
    return _gauss(np.clip(q, 0.0, 1.0).astype(np.float32), 2)


def gain_of(emis: np.ndarray, gmax: float, lift: float = 1.0) -> np.ndarray:
    """发光权重 → 线性增益；lift 整体抬升，gmax 只作用于发光权重。"""
    # 整体抬升 lift 倍后，高光只补差值，避免差距被放大。
    b = 2.0 ** (gmax * emis)
    extra = np.maximum(1.0, b - (lift - 1.0))
    return (lift * extra).astype(np.float32)


def render_preview(rgb: np.ndarray, gain: np.ndarray, knee: float = 0.14, k: float = 2.5) -> np.ndarray:
    """把 HDR 结果压回 SDR 查看：1.0 以下原样，以上保留结构不要死白。"""
    x = srgb_to_linear(rgb) * gain[..., None]
    y = np.where(x <= 1.0, x, 1.0 - knee * np.exp(-(x - 1.0) * k))
    return (linear_to_srgb(y) * 255.0).round().astype(np.uint8)
