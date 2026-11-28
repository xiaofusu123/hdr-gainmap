# 04 增益图（Gain Map）原理

前三篇讲的是"HDR 是什么"。从这一篇开始讲"怎么把一张 SDR 图变成 HDR，同时不破坏它"。

增益图（gain map）的思路只有一句话：**不改基图，另存一张"每个像素还能亮多少倍"的图。** 支持 HDR 的查看器把两者相乘，不支持的查看器只显示基图。

这比"用 AI 把 SDR 重建成 HDR"保守得多，也稳得多：基图是原图，不存在"猜错纹理"；所有不确定性都被压缩到一张低分辨率的灰度图里。

## 1. 为什么是"比值"而不是"重建"

一张 8bit SDR 图在保存时已经削顶：亮度超过 1.0 的部分被压成 1.0（或 255），信息不可逆地丢了。所以"从 SDR 恢复 HDR"严格说是不可能的——你只能**猜**。

猜法有两类：

| 路线         | 做法                     | 风险                 |
| ---------- | ---------------------- | ------------------ |
| 逆色调映射（ITM） | 用模型/曲线把 SDR 像素映射到更大的范围 | 猜错材质、高光膨胀、暗部过提、塑料感 |
| 增益图        | 不改基图，只存"还能亮几倍"的乘数      | 乘数估得不准；但基图永远正确     |

关键区别在于**信息放在哪**。ITM 把"HDR 长什么样"编码进生成模型，生成结果和原图可能对不上；增益图把"每个像素的余量"编码成一张图，显示端做一次乘法，结果永远以原图为底。

这也是为什么 Android 的 Ultra HDR、ISO 21496-1、以及苹果/谷歌的 HDR 图片都用增益图：它是**向后兼容**的。老设备看到的是完整的 SDR 图，不是"HDR 图的降级版"。

## 2. 三个角色

一个增益图文件由三部分组成：

| 部分                 | 内容                       | 作用                |
| ------------------ | ------------------------ | ----------------- |
| 基图（base / primary） | 完整的 8bit SDR 图像          | 老设备直接显示；新设备作为乘法的底 |
| 增益图（gain map）      | 单通道灰度图，通常是 8bit JPEG     | 每个像素的 log2 增益     |
| 元数据                | 增益范围、gamma、offset、HDR 容量 | 告诉解码器怎么解释灰度值      |

三者必须**同分辨率、同朝向、同一坐标系**（增益图可以降采样，但解码时要按同一网格对齐）。基图通常还带 ICC，保证 SDR 显示时的颜色正确。

## 3. 数学：从像素到增益

### 3.1 定义

设 SDR 基图某像素的线性光为 `Y_sdr`，目标 HDR 的线性光为 `Y_hdr`，则逐像素增益：

```text
pixel_gain = (Y_hdr + offset_hdr) / (Y_sdr + offset_sdr)
```

`offset` 是防止除零、并抑制暗部噪声被放大的小常数，默认 `1/64 = 0.015625`。注意它是加在**线性化、归一化后的值**上的，不是加在 8bit 码值上（DeepWiki 对 libultrahdr 的说明也确认：先做 sRGB 逆 OETF，再乘增益）[\[1\]](#r1)。

上面用 `Y` 写是为了简化。规范里 `pixel_gain` 是逐通道的：ISO 21496-1 支持 1 或 3 个通道，每个通道有自己的 `min/max/gamma/offset`[\[2\]](#r2)。XMP 的 `hdrgm:` 只支持单通道，所以"逐通道"必须走 ISO。

### 3.2 存成 log2

增益的范围可能很大（1 到几十），直接线性存会浪费码值。取 log2 后[\[3\]](#r3)：

```text
map_min_log2 = log2(min_content_boost)
map_max_log2 = log2(max_content_boost)
log_recovery = (log2(pixel_gain) − map_min_log2) / (map_max_log2 − map_min_log2)
recovery     = clamp(log_recovery, 0, 1) ^ gamma
encoded      = floor(recovery × 255 + 0.5)
```

* `map_min_log2` / `map_max_log2` 是"这张图的增益范围"，写进元数据。
* `gamma` 默认 1.0，一般不用改；它是对归一化值的整体幂变换。
* `encoded` 是 0–255 的灰度码值，存进 8bit JPEG。

解码是逆过程：

```text
recovery     = code / 255
log_recovery = recovery ^ (1/gamma)
log_boost    = map_min_log2 × (1 − r) + map_max_log2 × r        # r = log_recovery 归一化后
weight       = clamp((log2(max_display_boost) − capacity_min) / (capacity_max − capacity_min), 0, 1)
gain         = 2 ^ (log_boost × weight)
HDR          = (SDR + offset_sdr) × gain − offset_hdr
```

### 3.3 weight 是"按显示器能力打折"

`weight` 是增益图最巧妙的地方：它不是"有 HDR 就全量应用"，而是按**当前显示器能亮多少**在 log 域插值。

* SDR 显示器：`max_display_boost = 1`，`log2 = 0`，`weight = 0` → 增益 1 → 原图。
* 显示器峰值刚好等于 `capacity_max`：`weight = 1` → 全量增益。
* 介于两者之间：按比例给一部分增益。

这样同一张图在 400 nit 手机和 1600 nit 电视上都能"尽量用满自己的余量"，而不是一刀切。

### 3.4 一个数值例子

设 `Y_sdr = 0.5`（线性），`pixel_gain = 2`，offset 取 1/64：

```text
编码：log2(2) = 1.0；若 map_min=0、map_max=2.30，则 recovery = 1/2.30 = 0.4348
      encoded = floor(0.4348 × 255 + 0.5) = 111
解码：recovery = 111/255 = 0.4353；log_boost = 0.4353 × 2.30 = 1.0012
      gain = 2^1.0012 = 2.0017
      HDR = (0.5 + 0.015625) × 2.0017 − 0.015625 = 1.0165
```

和直接 `0.5 × 2 = 1.0` 差 1.6%，这是 offset 和 8bit 量化共同造成的，肉眼不可见。offset 的影响在亮部可以忽略，在暗部才显著——这正是它想要的效果。

## 4. 为什么 log2 + 8bit 够用

两个理由。

**第一，log2 让误差变成"比例误差"。** 8bit 把 `[map_min, map_max]` 均分 255 份，若 `gmax = 2.30`（即最大增益 2^2.30 ≈ 4.93），每份是：

```text
2.30 / 255 = 0.009020 (log2)
2^0.009020 = 1.00627  →  0.63% 的增益误差
```

0.63% 的亮度差低于人眼阈值（约 1–2%），所以 8bit 足够。若用线性存 1–4.93，每份是 0.0154，暗端相对误差约 1.5%；增益范围到 10 以上时，线性存的暗部精度会迅速崩掉，log2 不会。

**第二，显示端的 gain 是乘在基图上的，误差不累积。** 增益图只影响"乘数"，基图的 8bit 量化误差仍然存在，但那是 SDR 图本来就有的，不是增益图引入的。

> 注意：8bit 的增益图在"增益接近 1"的区域台阶最粗（相对误差固定为 0.4%，绝对增益差 0.004），但这块区域本来就不需要精确——乘 1.004 和乘 1.000 看不出区别。

## 5. 为什么用全分辨率

规范允许增益图是基图的 1/2 或 1/4（Android 参考实现默认缩放 4 倍）[\[3\]](#r3)，因为增益场本身是低频的：光照、环境光遮蔽、高光扩散都缓变。降采样的收益是体积（1/4 像素数、单通道再乘 1/3）。

本项目用**全分辨率 RGB 增益图**，理由是质量优先：

* 高频边缘（发丝、栏杆、玻璃描边）一侧亮一侧暗时，降采样会把亮侧增益糊到暗侧，产生"漏光"；全分辨率没有这个问题。
* 8bit 的量化台阶本来就只有 0.4%，再叠加 LANCZOS 降采样的插值误差，强边缘会出现可察觉的光晕。
* 增益图是 JPEG，DCT 本身已经吃掉了大部分冗余；全分辨率 RGB 的代价是文件变大，而不是画质变差。

代价也明确：Ultra HDR 文件比半分辨率单通道大数倍（1600×669 的样例从约 0.3 MB 涨到 0.87 MB，见 7.3）。这是有意的取舍——要小体积可以自己把增益图缩到 1/2 再写，规范允许。

仍然保留的细节是**抖动放在量化前**：`code × 255` 之后加三角分布 `U(0,1) − U(0,1)`，把平滑渐变的等值线圈打散。它必须在归一化之后加，否则会被后续的缩放平均掉。

## 6. 容器：增益图存在哪

增益图不是"一种文件格式"，而是**元数据 + 第二张图**的打包方式。目前有三套主流承载：

### 6.1 JPEG + Ultra HDR (Android)

一个 JPEG 文件里塞两张 JPEG[\[3\]](#r3)[\[4\]](#r4)：

```text
SOI
├─ APP0 JFIF
├─ APP1 Exif（DPI、Software 等）
├─ APP2 ISO 21496-1（主图：4 字节 stub）
├─ APP2 MPF（Multi-Picture Format，指向第二张图）
├─ APP1 XMP（GContainer 目录 + hdrgm 字段）
├─ 主图压缩数据（SDR 基图）
└─ SOI + APP1 XMP（完整 hdrgm）+ APP2 ISO（61 字节）+ 增益图压缩数据
```

三个硬约束（`hdrgainmap/ultrahdr.py` 里的注释写得很清楚）：

1. 主图 MPF 条目的属性必须是 `0x00030000`，偏移必须是 0（相对文件头）。
2. 增益图条目的属性必须是 0，长度必须等于增益图总长，偏移相对 **MPF TIFF 头**。
3. 主图长度和增益图偏移互相依赖（MPF 段长度取决于主图长度），要迭代到不动点；本项目最多 8 次。

这也是为什么"手写 Ultra HDR"容易出错：偏移基准有两个（文件头 vs TIFF 头），长度又互相咬合。

### 6.2 ISO 21496-1

ISO/IEC 21496-1:2025 是跨容器的增益图元数据标准[\[2\]](#r2)，JPEG、HEIF、AVIF 都能用。它把字段放在一个 APP2 段（JPEG）或 box（HEIF/AVIF）里，字段是 32bit 有理数，大端：

```text
命名空间 "urn:iso:std:iso:ts:21496:-1\0"
min_version(2) writer_version(2) flags(1)
base_headroom, alternate_headroom,
per-channel: min, max, gamma, base_offset, alternate_offset
```

`flags` 的 bit6（0x40）表示"使用基图色彩空间"，bit7（0x80）表示三通道。XMP 那套（`hdrgm:`）只支持单通道；要逐通道增益就得走 ISO。

三通道载荷的布局是"先两组头，再逐通道重复"：

```text
min_version(2)=0  writer_version(2)=0  flags(1)=0xC0
base_headroom  N/D       alternate_headroom  N/D
通道 0: min N/D, max N/D, gamma N/D, base_offset N/D, alternate_offset N/D
通道 1: 同上
通道 2: 同上
```

每组有理数 8 字节，三通道合计 `5 + 16 + 3×40 = 141` 字节，是单通道 61 字节的 2.3 倍。`base/alternate_headroom` 写的是 `log2(hdr_capacity_min/max)`；本项目 `base_headroom=0`、`alternate_headroom=gmax`，表示"这副 SDR 基图本身没有余量，最亮可到 2^gmax"。

Android Ultra HDR 1.1 同时写 XMP 和 ISO，读取端优先 ISO、缺失时回退 XMP[\[3\]](#r3)。本项目两者都写：主图放 4 字节 ISO stub（表示"元数据在增益图那边"），增益图放完整的 141 字节 ISO 段；XMP 仍写单通道 `GainMapMax`（取三通道最大值），让只认 XMP 的旧解码器也能拿到一个合理的整体增益。代价是旧解码器会忽略通道差异——这是兼容性回退，不是目标行为。

### 6.3 HEIF / AVIF：为什么这两家不加增益图

HEIF 系容器用 `tmap`（tone map）派生项承载增益图：一个 `tmap` item 用 `dimg` 引用"基图 + 增益图"两张图，item 数据里放 ISO 21496-1 的元数据，再配 `altr` 实体组让读取端在"派生 HDR / 基图"之间选[\[2\]](#r2)。AVIF 规范也把 `tmap` 列为可选项。

**本项目有意不实现 `tmap`**，原因是它和"质量优先"直接冲突：

| 方案           | 主图          | HDR 精度            | 老设备回退               |
| ------------ | ----------- | ----------------- | ------------------- |
| `tmap`（标准做法） | 8bit SDR    | 8bit 基图 × 8bit 增益 | 有，显示 SDR 基图         |
| 本项目现状        | 10/12bit PQ | 原生 10/12bit       | 无，靠查看器 tone mapping |

`tmap` 要求基图是 SDR 8bit，HDR 由"8bit 基图 + 8bit 增益图"重建——高光渐变只有 8bit 基图的精度，还叠一层 8bit 增益量化。而 HEIC/AVIF 本来就能直接存 12bit PQ，把主图降成 8bit 是纯粹的画质倒退。所以在"兼容"和"精度"之间，HEIC/AVIF 选了精度；要"一份文件同时喂饱新老设备"，用 JPEG + Ultra HDR。

补一句横向对照：PNG 第三版定义了 `cICP`、`mDCV`、`cLLI` 这些 HDR 相关 chunk，但没有增益图机制[\[5\]](#r5)；JXL 也没有对应的标准 box。它们靠"整张图直接写 PQ"的路线，本项目因此同样不加增益图。

| 格式      | 增益图                      | 依据            |
| ------- | ------------------------ | ------------- |
| JPEG    | ✅ XMP + ISO 21496-1 APP2 | Ultra HDR 1.1 |
| HEIC    | ❌（`tmap` 可用但不用）          | 保 12bit PQ    |
| AVIF    | ❌（同上）                    | 保 12bit PQ    |
| PNG     | ❌ 标准无此机制                 | PNG 3rd       |
| JPEG XL | ❌ 标准无此机制                 | ISO 18181     |

## 7. 本项目的增益图怎么算

0.4.0 的路线分三步：`light.py` 在 640px 上估计低频照明场（光源、漫反射、光束、空气透视、AO），`gainmap.py` 把照明折成每个像素的增益权重 `q ∈ [0,1]`，`light.adapt` 按画面统计自动决定峰值 `peak_nits`，最后由 `pipeline.py` 把 `q` 变成每通道的 log2 曝光并编码 PQ。完整推导、参数表与失效模式见 [13](13-light-simulation.md)。

### 7.1 先算光场，再算增益

```text
Y       = luma(rgb)
scene   = light.analyze(rgb, Y)      # irradiance/ao/depth/rays
cfg     = light.adapt(Y, scene)      # 自动 gmax、peak_nits
emis    = gainmap.emissive(rgb, cfg, Y, scene)
q       = gainmap.finalize(emis, spark, rays)
```

`emissive` 只用低频场，不做逐像素法线、可见性阴影或镜面叶瓣；这三者在二次元线稿上会把褶皱、发丝和描边误当几何，产生脏斑与硬黑块。

### 7.2 照明场

- 光源：`src = clip((Y - p97)/(max(Y) - p97), 0, 1) ** 1.4`。
- 漫反射：4 尺度高斯，尺度 `max(6, min(h,w)·0.055)·2^k`，权重 `sig^-1.75`。
- 光束：8 方向递推 `field = src + 0.88·shift(field)·τ`，40 步，`τ = 0.45 + 0.55Y`。
- 混合：`0.68·diffuse + 0.32·rays`。
- 空气透视：`exp(-1.1·depth)`，加 `0.06·(1-atten)·p90(Y)`，再按 p99.5 归一。

### 7.3 增益权重 q

```text
base = clip(emis - 0.45·spark, 0, 1)
qb   = (1 - exp(-base/p99.9·1.6)) / (1 - exp(-1.6))
q    = clip(qb + 0.35·spark + 0.30·rays, 0, 1)
q    = gauss(q, 2)
```

普通光照的完整动态范围进入 `qb`，不再额外压缩；只有 `spark`（星光、涟漪、硬高光）与 `rays`（光束）获得额外增益。平坦无光图 `emis=0` → `q=0`。

### 7.4 自动峰值

不指定 `--peak-nits` 时：

```text
t      = clip(p50/0.60, 0, 1)
cover  = clip(source_pct/12, 0, 1)
gmax   = round((2.2 - 0.6t)·0.70·(1 - 0.10·cover), 3)
peak   = round(203·2^gmax, 1)
```

| 图 | gmax | 峰值 |
|---|---:|---:|
| portrait 1000×1700 | 1.35 | 514 |
| 4x portrait 4000×6800 | 1.35 | 515 |
| 70MP 12960×5420 | 1.48 | 563 |
| 搜图神器 5800×3066 | 1.43 | 531 |
| 48298 1920×1080 | 1.45 | 553 |
| 1687 1433×2000 | 1.11 | 437 |

`--peak-nits N` 仍可作为手动上限；此时 `gmax = log2(N/203)`。

### 7.5 分通道与峰值钳位

```text
w_c    = clip(light_color_c^0.6, 0.80, 1.25) / luma(light_color)
tint_c = clip((lin_c/lum)^0.35, 0.85, 1.15)
expo_c = gmax · q · w_c · tint_c
```

逐像素按最亮通道等比缩放，保证任一通道 `expo_c <= gmax`，然后 `hdr = to_bt2020(lin·2^expo)·203`、PQ 编码。实测峰值略低于 `203·2^gmax`（514 vs 516），来自 BT.2020 混合与 PQ 量化。

### 7.6 两遍 JPEG 增益图

第一遍求每通道 `expo_max = max(gmax·q·w_c·tint_c)`；第二遍 `code = clip(expo/expo_max, 0, 1)·255`，加固定种子抖动后 clip 到 254，写成 8bit RGB JPEG（q100、4:4:4）。XMP 里 `GainMapMax = max(expo_max)`，三通道布局写 `[expo_r_max, expo_g_max, expo_b_max]`。

### 7.7 GPU

`gpufield.emissive` 只重算 `emissive` 的逐元素部分（smoothstep、guided、乘加），不做法线/阴影；`analyze` 始终在 CPU。`finalize` 在 CPU 上做，因为要回读分位数和 `spark/rays`。超大图（`Y.size > 20M`）在 1600px 上算 `q` 再放大，避免全分辨率判据占几 GB。

### 7.8 实测

portrait 1000×1700：gmax 1.35、峰值 514、均值 1.47×、最大 2.54×；4x 4000×6800：1.35/515/1.47×/2.54×；70MP：1.48/563/1.34×/2.79×；搜图神器：1.43/531/1.32×/2.69×；48298：1.45/553/1.40×/2.73×；1687：1.11/437/1.33×/2.15×。

## 8. 增益图 vs 色调映射

|       | 增益图                   | 色调映射（tone mapping）          |
| ----- | --------------------- | --------------------------- |
| 作用对象  | 已有 SDR 图 + 元数据        | 已有 HDR 图 → 适配显示器            |
| 方向    | SDR → HDR（扩展）         | HDR → SDR（压缩）               |
| 是否改基图 | 否                     | 是（输出新像素）                    |
| 兼容性   | 老设备看基图                | 输出固定，无法回退                   |
| 信息损失  | 只有增益估计误差              | 压缩掉的高光/暗部不可逆                |
| 典型标准  | Ultra HDR、ISO 21496-1 | ACES、Reinhard、Hable、BT.2390 |

两者经常被混为一谈，因为都叫"映射"。记住方向：**增益图是往上加余量，tone mapping 是往下压范围。**

## 9. 误差来源

1. **启发式估计**：`emissive` 是规则 + 滤波，不是物理反演。大面积平亮（白墙、天空）可能被判成"发光"而偏亮；暗图噪点可能被当成高光。
2. **增益图 JPEG 有损**：8bit 码值再经 DCT 压缩，强边缘可能出现 1–2 个码值的振铃；用高质量参数可压住。
3. **8bit 量化**：0.4% 的增益台阶，可忽略。
4. **分通道是启发式**：`w_c` 来自光源颜色、`tint` 来自像素色相，都不是光谱反演。极端饱和的纯色（纯红发光体）可能抬得偏多或偏少。
5. **offset 与暗部**：`1/64` 的 offset 让暗部增益有上限，深暗区不会被放大成噪点，但也限制了极暗区的提升。
6. **显示器差异**：`weight` 只是按峰值插值，没有考虑 ABL、环境光、面板 gamma。

## 10. 常见错误清单

1. **在 gamma 码值上乘增益。** 必须先线性化（见 [02](02-pq-and-brightness.md)）。
2. **增益图与基图分辨率/朝向上不一致。** 解码会错位；EXIF 转正必须在生成增益图之前做。
3. **把 `gmax` 当 `gmax_meta` 用。** 实际最大增益通常小于理论 `gmax`，用错会让画面整体偏亮。
4. **抖动加在量化前，不是缩放前。** 顺序错了噪声会被平均掉。
5. **主图 MPF 偏移按 TIFF 头算。** 主图偏移是相对文件头的，增益图才是相对 TIFF 头。
6. **只写 XMP 不写 ISO。** Android 16 等新系统优先读 ISO，缺失时行为不一致。
7. **以为增益图能"恢复"已削顶的细节。** 它只能给一个乘数；削顶区域乘完还是平的，只是更亮。

## 参考资料

<a id="r1"></a>**\[1]** DeepWiki. *google/libultrahdr — gain map application in linear light*. <https://deepwiki.com/search/02b63462-b5be-446c-9fbb-72afe2b9ee1d> （访问日期 2026-11-27）

<a id="r2"></a>**\[2]** ISO. *ISO/IEC 21496-1:2025 — Digital photography — Gain map metadata for image conversion — Part 1: Dynamic range conversion*. <https://www.iso.org/standard/86775.html> （访问日期 2026-11-27）

<a id="r3"></a>**\[3]** Android Developers. *Ultra HDR Image Format v1.1*（增益图公式、XMP 字段、GContainer、ISO 兼容段）. <https://developer.android.com/media/platform/hdr-image-format> （访问日期 2026-11-27）

<a id="r4"></a>**\[4]** CIPA. *DC-007: Multi-Picture Format*. <https://www.cipa.jp/std/documents/e/DC-X007-KEY_E.pdf> （访问日期 2026-11-27）

<a id="r5"></a>**\[5]** W3C. *PNG Specification (Third Edition)*（HDR 相关 chunk 与术语）. <https://www.w3.org/TR/png-3/> （访问日期 2026-11-27）

<a id="r6"></a>**\[6]** A. Chapiro. *A Perceptual Model of Adaptive HDR Image Rendering* (2023)（自适应 HDR 渲染的感知依据）. <https://achapiro.github.io/Tar23/Tar23.pdf> （访问日期 2026-11-27）
