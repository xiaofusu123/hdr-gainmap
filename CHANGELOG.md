# 更新日志

版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。Beta 期间次版本号可能包含不兼容变更，升级前请先看本节。

## 0.3.3 · 2026-11-28

### 变更

* **显存缓冲池**：`gpufield` 的缓冲区按字节数复用，池子默认最多 1GB，可用 `HDRGAINMAP_GPU_POOL_MB` 调整；`_sync()` 在两个阶段之间把待回收的缓冲立刻还池，盒滤波也在水平/垂直两步之间同步。峰值从"整条链十几张全幅 f32"降到"输入 + 一份临时图"。
* **超大图二维 dispatch**：单维工作组数上限 65535，70MP 的逐元素管线会超过；shader 改为 `gid.x + gid.y·65535` 的二维网格，不再受单维限制。
* **GPU 失败自动降级**：光场或 PQ 编码抛出显存类异常时，`gpu.disable()` / `gpufield.disable()` 记下原因并切回 CPU 重算，只提示一次，不让整张图失败。
* **及时释放全分辨率中间场**：新增 `light.Scene.release()`，判据算完即释放 `y` / `irradiance` / `ao` / `depth`（70MP 约 1.1GB）；增益统计改为按带计算（`_gain_metrics`），不再为几个数字保留一张全幅 `gain`。

### 修复

* **70MP 在 8GB 显存上 OOM**：旧版在 `wgpuDeviceCreateBuffer` 报 `Not enough memory left`；上面的池上限、阶段间回收与二维 dispatch 之后，12960×5420 可以 `--gpu auto` 跑通（0.3.2 在同一张卡上只能 `--gpu off`）。

### 精度

* 回退判据后复测 CPU 与 GPU 的 8bit 增益图：最大差 1 个码值，约 0.33% 的像素不同，其余完全相同——与 0.3.2 的"逐字节相同"结论在量化意义上一致。

### 新增

* `tests/test_roundtrip.py::test_avif_12bit_roundtrip_fidelity`：AVIF 12bit 往返误差 ≤2 的回归测试，没有 libaom 时自动跳过。
* `docs/04` §7.6 补显存与内存一节；`docs/08` §5.1 补 AVIF 保真度实测（`-crf 0` 已 YUV 无损、RGB↔YUV 往返 ≤2 LSB、GBR identity 不采用）。

### 不做

* 判据本轮不改，保持 0.3.2 的行为；R1–R11 的改进留到后续版本。

## 0.3.2 · 2026-11-28

### 变更

* **HEIC 改为 4:4:4**：`heic10` / `heic12` 通过 `enc_params={"chroma": "444"}` 走 HEVC Rext（实测 `yuv444p10le` / `yuv444p12le`），色度不再降采样；样张体积 0.36MB → 0.40MB（约 +15%），12bit 编码约 2.2s。代价是 Rext profile 的硬件解码器覆盖比 Main10 更窄。
* 六个产物现在统一 4:4:4（PNG/JXL 本来就无色度子采样），不再有"HEIC 是唯一 4:2:0"的例外。

### 修复

* **并行编码时 HEIC 位深串台**：`pillow-heif` 的 `SAVE_HDR_TO_12_BIT` 是进程级全局量，`heic10` 与 `heic12` 同时编码时会互相覆盖，导致 `heic10` 偶尔写成 12bit。现在用模块级锁把"设标志 + 编码"包成临界区。

### 不做

* HEIC/AVIF 不实现 `tmap` 增益图：标准做法要求主图退回 8bit SDR，与 12bit PQ 直出的精度冲突。
* PNG/JPEG XL 不加增益图：两个标准都没有对应机制。

## 0.3.1 · 2026-11-28

### 新增

* **GPU 光场**（`hdrgainmap/gpufield.py`）：`emissive` 的全分辨率模糊整体搬到显卡——盒滤波走扫描线前缀和（Hillis–Steele + 段偏移 + 窗口差分），垂直方向先转置复用同一内核，导向滤波与逐元素算子串成一条显存内的链，只在算分位数时回读。与 CPU 版差异：模糊 1e-6 量级、`emis` 最大 8.2e-4（p99 7.9e-6）、8bit 增益图逐字节相同。
* 构建结果与 `--json` 增加 `field` 字段，CLI 的加速行会区分"光场 + 编码"与"仅逐像素"。

### 变更

* **导向滤波改用居中方差**：`E[(x−μ)²]` 取代 `E[x²]−μ²`。原式在 f32 里是两个大数相减，平坦区会丢几位有效数字；改后 CPU 与 GPU 的 `illum` 差从 1.5e-4 降到 3.9e-5。
* **`spark` 的分母下限从 `1e-4` 抬到 `1e-3`**：暗背景上的单像素噪点不再被放大成"高光"，孤立星点仍保留。两处改动合起来，8bit 增益图在两个后端逐字节相同，16bit 只有 0.9% 像素差 1 个 LSB。

### 性能

* 3840×1605：全流程 38.0s → 23.5s（`gain` 7.8s → 1.8s、PQ 4.0s → 0.12s、增益图 5.13s → 0.98s）。剩余大头是 AVIF 12bit 4:4:4 的约 20s。
* 1600×669：CPU 4.8s、GPU 4.5s——小图基本打平（首次编译管线约 1.6s），`--gpu auto` 在 2MP 以上收益最稳。

## 0.3.0 · 2026-11-28

### 新增

* **GPU 加速**（`hdrgainmap/gpu.py`）：PQ 编码与增益系数用 WebGPU 计算着色器跑在显卡上（wgpu 0.33，Vulkan/D3D12/Metal 均可）。逐块上传、原子最大值求峰值。可用 `--gpu off` 关闭，缺 `wgpu` 时自动回退。
* **共享查找表**（`hdrgainmap/lut.py`）：sRGB 解码、tint、exp2、PQ 四张表用 float64 建好，CPU 与着色器采样同一段线性插值，不再各算各的 `pow`。GPU 与 CPU 的 16bit 码值最多差 1 个 LSB，增益系数（log2）逐位一致。
* **并行编码**：`-j/--jobs` 让多个格式同时落盘（`avif`/`jxl` 是子进程，`png` 的滤波按块并行，`heic`/`jpeg` 在各自线程）；AVIF 的 `-threads` 按并行度回填，避免抢占。
* **并行校验**：`--validate` 对多个产物并发校验。
* **PNG 分块滤波**：`_filter` 改成先算整块 5 种候选再取最小，块间无递推，可多线程；与逐行串行结果逐字节一致。

### 变更

* **对比图重做**：左右并排在半宽下细节不可辨，改为上下两行各占满整宽，带标题与分隔。
* `--jobs` 默认 4；JSON 输出新增 `gpu`（适配器信息）与 `workers`（并行路数）。
* CPU 路径同步改用查表，PQ 结果比原来在 float32 里 `x^m1 ** 78.84` 更接近双精度真值（旧算法自身约 0.9 个 16bit 码值误差）。
* 版本号推进到 `0.3.0b1`（`pyproject.toml`、`__init__.py`、Ultra HDR 的 `Software` 字段）。

### 性能（1600×669 / 3840×1605）

* 1600×669：纯 CPU 串行 7.2s → 4 路并行 + GPU 4.2s；PQ 编码 0.27s → 0.13s，增益图 0.38s → 0.12s。
* PQ 阶段在 3.84MP 上 CPU 1.37s → GPU 0.09s（约 16×）；6.2MP 上 GPU 约 0.2s。
* 3840×1605（6.2MP）：46.7s → 30.6s；增益图 3.76s → 1.03s（3.7×）。
* 剩余瓶颈：光场分析仍在 CPU（8.5s @ 6.2MP），AVIF 12bit 4:4:4 无损约 20s。

## 0.2.0 · 2026-11-27

### 新增

* **光场分析**（`hdrgainmap/light.py`）：光源提取 → 8 方向光线步进 → 4 尺度漫反射扩散 → 深度代理 → 大气消光 → 环境光遮蔽 → 光色。自适应参数改由光场驱动，不再只看全局直方图。
* **分通道增益**：增益图从 8bit 灰度改为 8bit RGB、全分辨率；每个通道有自己的 `gmax_c`，由光色与表面色偏共同决定。
* **PNG 规范字段**：写 `mDCV`（BT.2020 / D65 / 1000 nits 上限 / 0.005 nits 下限）与 `cLLI`（MaxCLL = MaxFALL = 实际峰值）。
* **ISO 21496-1 三通道载荷**：Ultra HDR 的增益图侧写 141 字节（`flags = 0xC0`），主图侧保留 4 字节版本存根。
* **JPEG XL 的 DPI**：通过 `-x exif=` 把分辨率写进容器 `Exif` box，并用 `--compress_boxes=0` 保持明文可读。
* 本文件；技术文档集重写为 12 篇。

### 变更

* **统一 PQ + BT.2020**：移除 `--transfer` 与 HLG 输出路径。HLG 只作为标准对照留在文档里。
* **增益图改全分辨率**：不再默认半分辨率，避免量化误差与插值误差叠加成高光光晕；体积代价接受。
* **CLI**：移除 `--transfer`、`--gain-fullres`。
* **文档**：五种格式各成一篇（JPEG/Ultra HDR、PNG、HEIC、AVIF、JPEG XL），光、透视、术语表独立成篇；版本历史从 README 移入本文件。
* 根 README 与 `docs/README.md` 重排，语言切换改为页首/页尾双语入口。

### 修复

* JPEG XL 读端一律显示 72 DPI（容器里没有分辨率字段）。
* AVIF 的 `full_range` 实际为 0（limited range），文档先前写作 1。
* 早先的 ISO 21496-1 有理数曾按小端写入，`0.89387586` 会被读成约 `75`、高光变黑；现固定大端，并有逐字节回归测试。

### 移除

* `THIRD_PARTY_NOTICES.md`：依赖与工具许可证并入 README 的“许可与第三方”一节。
* README 的“参考”一节：标准链接直接标在正文。

## 0.1.2 · 2026-11-27

### 新增

* JPEG XL 输出（`hdrgainmap/jxl.py`）：24bit、PQ + BT.2020，PFM 中转、`--override_bitdepth=24 -d 0` 无损编码；`cjxl` 缺失时该格式单独报错，不影响其余产物。
* 校验器补 JXL 分支；CLI 的 `-f` 接受 `jxl`；测试覆盖 24bit 往返。

### 变更

* 六种产物（JPEG/PNG/HEIC10/HEIC12/AVIF/JXL）共用同一条增益曲线。
* 示例图与 README 同步到 24bit JXL。

## 0.1.1 · 2026-11-27

### 变更

* Ultra HDR 固定 1.1：XMP `hdrgm` 与 ISO 21496-1 始终同写（大端），移除 `--write-iso`。
* 修正 ISO 解析与 XMP/ISO 交叉校验；MPF 长度/偏移迭代更稳。
* 示例图重出，README 更新。

## 0.1.0 · 2026-11-25

首个打包发布的 Beta。

### 新增

* 五种产物：Ultra HDR JPEG、16bit PNG（PQ/HLG）、10/12bit HEIC、12bit AVIF。
* 自适应增益算法：光照图 + 辐照度扩散 + 环境光近似 + 大面积平亮惩罚，指数饱和去光晕，量化前抖动。
* 容器级校验器（`--validate`）、原子写入、分块编码。
* `pyproject.toml` 打包、MIT 许可证、第三方声明、中英双语 README、pytest 用例。
