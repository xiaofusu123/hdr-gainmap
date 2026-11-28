"""hdr-gainmap：把 8bit SDR 插画转成 HDR 母版。"""
__version__ = "0.4.0"

from . import avif, color, gainmap, heic10, jxl, png16, ultrahdr  # noqa: F401
from .pipeline import FORMATS, QUALITY, build               # noqa: F401
