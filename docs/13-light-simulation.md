# 13 光照模拟：从 2D 亮度场到绝对亮度

> 本文描述 0.4.0 的实现。早期原型的逐像素法线、屏幕空间硬阴影与 Blinn–Phong 高光已经移除：它们在二次元线稿上会把褶皱、发丝和描边误当几何，产生脏斑和硬黑块。现在回到低频、平滑的照明场，只保留能稳定解释画面的部分：光源检测、多尺度漫反射、定向光束、空气透视与 AO。

## 1. 四条不变量

1. **全图都有亮度信息**：每个像素都参与 `q` 的计算，背景也有一个由场决定的值，不是"只抬高光"。
2. **`q` 可以为 0**：没有光、没有反射、没有散射的区域保持 0；不加强制底噪。
3. **增益由光照决定**：`q` 来自光源、漫反射、光束、AO 与空气透视，而不是固定的亮度阈值。
4. **PQ 从 0 到峰值**：峰值由画面统计自动计算，不写死 1000 nits。

## 2. 符号

| 符号 | 含义 |
|---|---|
| `Y` | 线性 BT.709 亮度，`0..1` |
| `low` | 640px 降采样亮度场 |
| `E` | 相对辐照度场，按 p99.5 归一 |
| `q` | 增益权重，`0..1` |
| `gmax` | 最大 log2 增益，单位 EV |
| `peak_nits` | 自动峰值，`203·2^gmax` |
| `spark` | 局部峰值（星光、涟漪、硬高光） |
| `rays` | 定向光束场 |

## 3. 管线总览

```text
prepare_image
  → y = luma(rgb)
  → scene = light.analyze(rgb, y)       # 640px 上算，再双线性放大
  → cfg   = light.adapt(y, scene)       # 自动 gmax / 峰值
  → emis  = gainmap.emissive(rgb, cfg, y, scene)
  → q     = gainmap.finalize(emis, spark, rays)
  → L_c   = 203 · Y_c · 2^(gmax · q · w_c · tint_c)
  → PQ 编码 / 8bit 增益图 / 容器封装
```

`light.analyze` 在 640px 上计算全部低频场；大图（`y.size > 12M`）在 1600px 上算 `q` 再放大，避免全分辨率 CPU/GPU 判据占几 GB。

## 4. light.analyze

### 4.1 光源

```python
hi   = percentile(ys, 97)
src  = clip((ys - hi) / (max(ys) - hi), 0, 1) ** 1.4
```

`src` 是"画面里最亮的那一小撮"的软掩膜，不依赖绝对亮度。没有超过 p97 的像素时 `src` 全 0，图被当作无光源。

### 4.2 漫反射与光束

- **漫反射**：4 个尺度的高斯，`base = max(6, min(h,w)·0.055)`，`sig = base·2^k`，权重 `sig^-1.75`。大尺度权重更高，得到柔和的低频光池。
- **光束**：8 方向递推 `field = src + 0.88 · shift(field) · τ`，40 步；`τ = 0.45 + 0.55·ys`，亮处透光更强。
- 两者按 `0.68·diffuse + 0.32·rays` 混合（`RAY_MIX=0.32`）。

### 4.3 空气透视与 AO

```python
depth  = 0.55·vertical + 0.45·(1 - clip(contrast/p90))
atten  = exp(-1.1·depth)
E      = E·atten + 0.06·(1-atten)·p90(Y)
E     /= percentile(E, 99.5)
```

`vertical` 是画面纵向梯度，`contrast` 是局部对比度；远景同时更"雾"、更暗。AO 用局部/大范围亮度比 `clip((near+0.02)/(far+0.02), 0.45, 1)^0.9`，只用于环境光项，不产生硬阴影。

## 5. gainmap.emissive（普通光照）

```python
illum = guided_filter(Y, gauss(Y, r_illum), r_illum/2)
lit   = smoothstep(p38, p99, illum)          # 平坦图 p99-p38 很小时 lit=0
peak  = Y / (gauss(Y, 25) + 1e-3)
spark = smoothstep(1.45, 2.90, peak)
area  = gauss(lit, min/8)
pen   = 0.55 · smoothstep(0.35, 0.85, area) · (1 - 0.7·spark)
lit  *= 1 - pen
irr   = smoothstep(0.35, 0.85, scene.irradiance)
far   = gauss(Y, min/20)
env   = smoothstep(0.02, 0.45, far) · clip(ao, 0.45, 1)
amb   = 0.10 · env                          # 仅在有光源时
white = smoothstep(0.92, 1.0, Y) · (1-pen)
```

`emis` 由五项加两个柔化项：

```python
emis = base_lit·lit + base_irr·irr + base_spark·spark + base_white·white + amb
emis += 0.10 · gauss(0.55·lit + 0.45·irr, min/36)      # 漫反射回弹
emis += 0.30 · (0.55·g(spark,r) + 0.30·g(spark,3r) + 0.15·g(spark,8r))
emis = 0.16·gauss(emis,3) + 0.84·emis
```

大面积亮区会被 `area penalty` 压回去，避免白墙、天空整片抬亮；小面积高光保留。

## 6. finalize：不压缩普通光照

```python
base = clip(emis - 0.45·spark, 0, 1)
p    = percentile(base, 99.9)
qb   = (1 - exp(-base/p·1.6)) / (1 - exp(-1.6))
q    = clip(qb + 0.35·spark + 0.30·rays, 0, 1)
q    = gauss(q, 2)
```

- `qb` 是普通光照的完整动态范围，**不再乘 0.44 或加 0.24 的底**。
- 额外增益只加在 `spark` 与 `rays` 上：星光、涟漪、硬高光、光束可比普通区域多约 0.35–0.65 的 `q`。
- `p <= 1e-6`（无光）返回全 0。

## 7. 自动峰值

不指定 `--peak-nits` 时：

```python
t     = clip(p50/0.60, 0, 1)
cover = clip(source_pct/12, 0, 1)
gmax  = round((2.2 - 0.6t) · 0.70 · (1 - 0.10·cover), 3)
peak  = round(203 · 2^gmax, 1)
```

- 明亮的图 `t` 大，`gmax` 小，峰值收敛；暗图峰值更高。
- 光源覆盖越多，`gmax` 略收敛，避免大面积过曝。
- 显式 `peak_nits=...` 时 `gmax = log2(peak/203)`，作为手动上限保留。

实测自动值：

| 图 | gmax | 峰值 |
|---|---:|---:|
| portrait 1000×1700 | 1.35 | 514 |
| 4x portrait 4000×6800 | 1.35 | 515 |
| 70MP 12960×5420 | 1.48 | 563 |
| 搜图神器 5800×3066 | 1.43 | 531 |
| 48298 1920×1080 | 1.45 | 553 |
| 1687 1433×2000 | 1.11 | 437 |

## 8. 从 q 到绝对亮度

```text
L_Y = 203 · Y · 2^(gmax·q)
```

逐通道：

```text
w_c    = clip(light_color_c^0.6, 0.80, 1.25) / luma(light_color)
tint_c = clip((lin_c / lum)^0.35, 0.85, 1.15)
expo_c = gmax · q · w_c · tint_c
```

逐像素按最亮通道等比缩放，保证任一通道 `expo_c <= gmax`；然后 `BT.2020` 混合、乘 203、PQ 编码。实测峰值略低于 `203·2^gmax`（如 514 vs 516），来自 BT.2020 混合与 PQ 量化。

## 9. 数值验证

portrait 1000×1700：gmax 1.35、峰值 514、均值 1.44×、最大 2.54×；4x 4000×6800：1.35/515/1.44×/2.54×；70MP：1.48/563/1.32×/2.79×；搜图神器：1.43/531/1.33×/2.69×；48298：1.45/553/1.38×/2.73×；1687：1.11/437/1.32×/2.15×。

## 10. 局限

- 光源检测基于亮度 p97，大面积柔和光源（阴天、白墙反光）可能只被当成普通亮区。
- 没有真实深度：`depth` 是纵向梯度 + 对比度的代理，近景遮挡关系可能错。
- 没有多次弹射：`irr` 是屏幕空间的一次散射近似。
- 大图（>12MP）走 1600px 低频 `q`，极细的星芒会被平滑掉。

## 参考资料

- ITU-R BT.2100-3, *Image parameter values for high dynamic range television*, 2025.
- ITU-R BT.2408-9, *Guidance for operational practices in HDR television production*, 2026.
- ISO/IEC 21496-1:2025, *Gain map metadata for image containers*.
- Android, *Ultra HDR Image Format v1.1*.
- Banterle et al., *Advanced High Dynamic Range Imaging*, 2nd ed.
- He, Sun & Tang, *Guided Image Filtering*, ECCV 2010.
- Goral et al., *Modeling the Interaction of Light Between Diffuse Surfaces*, SIGGRAPH 1984.
- McGuire et al., *Scalable Ambient Obscurance*, HPG 2012.
- Wikipedia: Rayleigh scattering, Beer–Lambert law, aerial perspective, rendering equation.
