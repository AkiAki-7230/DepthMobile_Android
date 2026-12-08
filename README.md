# DepthMobile

DepthMobile 是一个在 Android 端离线运行的单目深度与行人辅助避障原型。当前主线已经恢复到 2026-08-14 本对话最后确认的 `YOLO26n-depth` 版本。

## 当前主线

- 模型：`YOLO26n-depth`，NCNN `384 × 384`。
- 相机：CameraX 分析帧优先使用 `384 × 288`，原生层按比例缩放并 LetterBox 到 `384 × 384`。
- 深度：原生 NCNN 推理输出稠密深度图；Kotlin 层执行时序平滑和异常保护。
- 避障：检测中央低矮障碍、近距离大面积正面墙体，并评估左/中/右区域用于提示方向。
- 提示：画面显示米制矢量等深线、危险区域、距离和 FPS；风险触发时播放滴声，危险级别同时振动。
- 运行：完全离线，当前 APK 仅打包 `arm64-v8a`。

当前构建不再启用 2026-08-19 另一轮实验加入的 `YOLO26s-depth 640`、硬件深度融合和重力三维占用模块。那一版已完整保存在 `recovery_backups/2026-08-24-other-chat-state/`，不会丢失。

## 几何等深线

Android 默认显示 **0.5、1、1.5、2、3、5 米**的等深线。以模型当前帧的有限米制深度作为观测，在有效图像区域内自适应拟合局部逆深度平面。若模型深度可视为相机轴向深度，针孔模型下平面在图像中的逆深度为 `1/Z = a·x + b·y + c`。给定层级 `d`，直接求解 `a·x + b·y + c = 1/d` 与局部矩形的交集，得到亚像素线段。

同层线段通过共享边上的端点、切向一致性和观测深度进行匹配。对每条足够长的关联链，按弧长采样，用最小二乘和控制点二阶差分正则项拟合整条三次 B 样条。开曲线固定首尾，闭曲线使用周期基函数。拟合结果需要同时满足相对原折线最多 2.5 像素的采样偏差和目标深度支持，检查失败时输出关联折线。Android 和 SVG 使用与样条等价的三次 Bézier 分段渲染。原生重建独立求解各个层级。Android 随后按层级、端点与曲线中点匹配相邻更新中的曲线，分配跟踪 ID。仅当分段结构一致、控制点变动较小且平滑结果仍受当前深度支持时才做控制点 EMA。曲线失配或观测缺失时使用当前帧结果。

模型不支持的区域、深度突变和没有唯一等值线的常深度平面可能留空。输出包含米制层级、向量曲线和由平面拟合残差得到的分数。Android 用线条透明度表示该分数，障碍预警仍使用独立的深度分析路径。

点按主界面右下角的模式按钮，即可切换几何等深线和旧版轮廓。ADB 冷启动参数仍可用于固定模式。旧模式沿用相对深度和原有输入处理，离线实验提供固定米制阈值的 `findContours` 基线。

```powershell
adb shell am force-stop com.example.depthmobile
adb shell am start -n com.example.depthmobile/.MainActivity --es contours legacy
```

### 离线导出与合成验证

使用支持 C++17 的主机编译器构建与 Android 共用的几何核心。输入文本首行是 `width height`，后续按行提供以空白分隔的米制深度值，用 `nan` 表示无效观测。输入应先移除模型的 LetterBox 填充。输出为 `output_prefix.json` 和 `output_prefix.svg`，坐标以深度图采样格为基准。几何测试覆盖已知平面、曲面、常深度、填充边界和遮挡。

```text
cmake -S tools/isodepth -B build/isodepth
cmake --build build/isodepth --config Release
ctest --test-dir build/isodepth -C Release --output-on-failure
isodepth_export depth.txt output_prefix 0.5 1 1.5 2 3 5 --method=spline --repeat=5
```

多配置生成器的可执行文件位于 `build/isodepth/Release`。导出的 JSON 中，`spline` 标记该曲线是否通过整线拟合检查，`reconstruct_ms` 记录每次重建耗时。拟合分数表示局部模型与输入的符合程度。

### 几何对照实验

安装 Python 的 NumPy 和 OpenCV 后，下面的脚本将同一张深度图、米制层级和有效区域送给五组方法。两组传统基线是固定米制阈值的 `findContours` 和 Marching Squares。三组原生消融是 `segments`（独立线段）、`linked`（关联折线）和 `spline`（整线样条，通过检查后输出）。单配置生成器下，可执行文件直接位于 `build/isodepth`。

```powershell
python tools/isodepth/benchmark.py --exporter build/isodepth/Release/isodepth_export.exe --output build/isodepth-report.json --repeats 5
```

默认数据包括解析斜面、曲面、遮挡、深度突变、缺失观测和固定视点加噪序列。脚本输出对称 Chamfer、真值到预测的平均距离（MCD）、容差内精确率和召回率、多余片段、缺失连通分量、闭环数量误差、相邻已配准帧的 Chamfer，以及原生拟合实际通过的次数。双向距离在任一边为空时留空，缺失和误检仍计入分量统计。原生拟合分数另用十等宽分箱计算 ECE 和 Brier 分数。事件定义为一条预测曲线至少 90% 的采样点落在真值容差内，默认容差 2 像素。

对于有多个真值连通分量的深度层，`merge_candidates` 统计疑似错连的预测曲线。一条预测曲线若在距离容差内覆盖两个或更多真值分量，且对每个分量都覆盖至少一半的采样点，就计作一次。真值分量距离较近时，需结合图像复核候选。

可通过 `--baselines-only` 只运行两组传统基线。接入独立真值时，用 `--manifest cases.json` 指定 JSON 数组。每条记录提供 `scene`、`frame`、`depth`（二维米制 NPY）和 `truth`（JSON，键为米制层级，值为由 `[x,y]` 折线组成的数组，闭环重复首点）。文件路径相对于清单。仅在帧已配准时设置 `registered_sequence`，用于帧间比较。选填 `axial_depth` 和 `ray_range` 两份与预测同网格的独立真值 NPY，脚本会在共有的有效样本上分别计算米制 MAE、AbsRel 和 δ1，供核对模型的深度定义与尺度。

两组传统基线的主机耗时包含 Python 实现开销。原生重建耗时由 C++ 导出器计时，手机端性能使用下述真机采集。

### Android 真机性能采集

使用新构建的调试 APK，固定手机、场景和模式分别采样。性能记录包括推理和轮廓更新延迟、渲染前的端到端延迟、处理帧率，以及每 60 帧采样一次的进程 PSS。统计中的最大 PSS 是采样值的最大值。

```powershell
adb shell am force-stop com.example.depthmobile
adb shell am start -n com.example.depthmobile/.MainActivity --ez profile_contours true
# 相机开始稳定处理后持续采集，至少覆盖一次 PSS 采样
adb logcat -d -s DEPTH_PERF:D | Set-Content -Encoding UTF8 build/depth-perf.log
python tools/isodepth/mobile_metrics.py build/depth-perf.log --output build/mobile-report.json
```

默认模式记录为 `tracked`。启动命令加 `--es contours spline_raw` 可测无曲线跟踪版，`--es contours legacy` 可测旧版，`--ez stabilize_contour_depth true` 启用实验深度滤波。也可用下方脚本依次采样前三种现有模式。配对采集会运行多套重建并写盘，评估持续运行 FPS 应另外采样，期间保持相机和场景固定，不点采集按钮。

### 手机采集与同帧对照

用支持 ARM64 的 Android 手机，开启 USB 调试并授权电脑。以下命令从项目根目录运行，Python 侧使用上面基准实验所需的 NumPy 和 OpenCV。有多个 ADB 设备时，使用 `--serial` 指定手机。`install` 默认优先安装 `build/phone/DepthMobile-capture-debug.apk`，也可通过 `--apk` 指定 Gradle 产出的调试 APK。

```powershell
python -B tools/isodepth/phone.py install
python -B tools/isodepth/phone.py validate
```

`validate` 在手机上调用 APK 自带 JNI 库，检查已知平面、LetterBox 接缝、深度突变、缺失观测和曲面场景，并拉回自检 JSON。允许相机权限后，在取景稳定时点左下角 **采集 20 帧**。看到完成提示后运行下面的命令，脚本拉取最近一次采集并输出 `report.json` 和首帧对照图 `paired-preview.png`。图从左到右分别是旧版、原始样条和带跟踪样条。固定机位且场景静止时加 `--fixed-view`，此时才计算跨帧位移。可用 `--output-root` 按场景保存到不同目录。

```powershell
python -B tools/isodepth/phone.py pull --fixed-view
python -B tools/isodepth/phone.py profile --seconds 25
```

每帧包含小端 `depth.f32`、模型输入 `rgb.jpg`、App 原生旧版生成的 `legacy.rgba` 和 `frame.json`。元数据包含相机时间戳、有效区域、米制层级、方法运行顺序、耗时和样条结果。机型和 SDK 版本记录在 `session.json`。采集对照让原版 JNI 和原始样条 JNI 使用同一份模型深度，各重建方法轮换执行顺序。正常显示模式下，旧版仍使用平滑深度。原版的相对深度轮廓适合做同图显示和计时对照。米制层级的精度基线使用离线的固定阈值 `findContours` 与 Marching Squares。

报告还提供相邻米制层的候选对应。它用开放曲线端点、方向与原始深度的单调变化做筛选，只保留双向唯一的匹配。结果用于检查真机数据支持哪些跨层关联，匹配率的分母是较近层的开放曲线数。它尚未用于修改重建结果。

重新分析既有采集即可生成跟踪诊断。报告的 `tracking_gate_totals` 按当前帧曲线累计各关口结果，首帧不计入。新版采集直接记录手机上的长度、质心和形状筛选结果，历史采集用旧版端点和中点规则复算。两个版本的各关口计数应与接续率和平滑率一起查看。固定机位时，`fixed_view_by_level` 还列出各米制层相邻两帧的曲线数量和点集距离，任一帧该层无曲线时距离为 null。

```powershell
python -B tools/isodepth/phone_report.py build/phone/<采集目录> --fixed-view --output build/phone/tracking-diagnostics.json
```

为测量米制误差，可把手机固定、正对一面覆盖画面中央的墙，量取垂直于墙面的镜头到墙距离，再用 `pull --fixed-view --wall-m 2.0` 分析实测为 2.0 米的序列。该选项只在中央区域评估轴向深度。墙面没有跨深度变化时可用于测距，涉及曲线定位的实验需要斜面、墙地交界或其他能独立标注的场景。

如果有配准的独立真值，可用 `analyze --capture-dir <目录> --truth-manifest <文件>`。清单以 `"000"`、`"001"` 等帧目录名为键，各帧可指定 `axial_depth`、`ray_range` 和 `contours`。前两项是与无填充深度网格等尺寸的 `.npy`，后者是以米制层级为键的曲线 JSON，路径相对于清单。报告分别计算深度 MAE、RMSE、AbsRel、δ1，以及曲线误差与置信度可靠性。若需要单独估计几何模块误差，可把独立轴向真值深度和曲线一起送入离线 `benchmark.py`，再与输入为手机预测深度的结果并排比较。

报告的 `independent_truth_coverage` 显示有深度参考和有轮廓参考的帧数。平墙测距只增加深度参考覆盖，轮廓可靠性计算需要独立的轮廓参考。

新版调试采集还会对同一帧运行原始深度和运动门控 EMA 两条样条路径。报告记录 `depth_gate_totals`、`gated_depth_total`（滤波与重建之和）及分层位移统计。采集目录中的 `gated_depth.f32` 保存滤波后的整张深度图。预览对照图最右侧是运动门控版。默认实时界面仍用原始深度。要打开实验预览，可在 ADB 启动命令中加入 `--ez stabilize_contour_depth true`。配合 `--es contours spline_raw` 可关闭曲线跟踪，单独观察输入滤波的作用。运动门控比较相邻帧的亮度图变化，在画面变化、纹理不足或时间戳间隔过大时回到当前深度。

## 主要代码

| 文件 | 作用 |
| --- | --- |
| `app/src/main/cpp/NativeNcnn.cpp` | 加载 YOLO26n-depth、图像预处理和 NCNN 推理 |
| `app/src/main/cpp/IsodepthGeometry.cpp` | 局部几何建模、米制线段生成、关联和曲线拟合 |
| `app/src/main/java/com/example/depthmobile/DepthAnalyzer.kt` | 相机帧转换、推理调度、平滑、检测与渲染编排 |
| `app/src/main/java/com/example/depthmobile/ObstacleDetector.kt` | 低矮障碍、正面墙体和左右通行区域判断 |
| `app/src/main/java/com/example/depthmobile/ObstacleAlerter.kt` | 滴声、方向音和振动提示 |
| `app/src/main/java/com/example/depthmobile/view/DepthOverlayView.kt` | 深度覆盖层、等深线、告警和 FPS 显示 |

## 跨设备米制校准

YOLO26n-depth 的 NCNN 图已经输出米制深度。App 在模型输出端另外提供一个全局残差比例，配置文件是：

`app/src/main/assets/depth_metric_calibration.properties`

默认 `correction_scale=1.0`，因此没有合格数据时不会改变模型原始结果。将来只允许使用多手机数据和整机留出验证生成新配置，用户端不需要执行任何校准。

标定 CSV 格式：

```csv
device_id,sample_id,predicted_m,ground_truth_m
phone_a,wall_050_001,0.56,0.50
phone_b,wall_050_001,0.53,0.50
```

运行开发工具：

```powershell
python tools/calibrate_depth_scale.py depth_samples.csv `
  --output app/src/main/assets/depth_metric_calibration.properties
```

工具使用与 Ultralytics 相同的 log-depth 全局比例思路，按设备进行留一验证；只有校准后的留出设备 `delta1` 提升且 `AbsRel` 不恶化时才输出新比例，否则继续输出恒等比例。

另有 `depth_calibration_tool.py` 与 `CalibrationActivity`（1/2/3/5 米四点采集）组成的单设备流程。该流程只做"按距离留一"验证，无法排除设备间差异，因此**只适合本机自查**：它写出的系数不要提交进发布配置。发布用的 `correction_scale` 仍必须由上面的多设备脚本生成。

旧 MATLAB 镜头参数没有记录对应手机身份，因此不会再自动应用到所有设备。只有在 `CameraCalibration.kt` 中补齐经过确认的厂商和型号后才会启用；未知设备直接使用 CameraX 原图，避免错误畸变参数破坏模型输入。

## 构建

在项目根目录运行：

```powershell
.\gradlew.bat :app:assembleDebug
```

### OpenCV 依赖（首次构建前必做）

仓库不包含 OpenCV 的预编译库（`sdk/native/libs`、`staticlibs`、`3rdparty`，合计约 510 MB）。
请先下载 **OpenCV 4.10.0 Android SDK**，再把它补齐到本仓库：

1. 从 opencv.org 的 releases 页下载 `opencv-4.10.0-android-sdk.zip`；
2. 解压，找到 `OpenCV-android-sdk/sdk/native/`；
3. 把其中的 `libs/`、`staticlibs/`、`3rdparty/` 三个目录复制到本仓库的 `sdk/native/` 下；
4. 目录结构应为 `sdk/native/libs/arm64-v8a/libopencv_java4.so` 等，然后即可执行上面的构建命令。

本项目只打包 `arm64-v8a`，如需精简，可只保留这三个目录下的 `arm64-v8a` 子目录（`sdk/build.gradle` 已设置 `abiFilters`）。

普通调试 APK 会写入 `app/build/outputs/apk/debug/app-debug.apk`，每次构建都可能覆盖它。当前跨设备校准开发版另外保存在：

`releases/DepthMobile-YOLO26n-depth-cross-device-calibration-20260825-debug.apk`

本次校准改动与验证记录见 `releases/CALIBRATION-20260825.md`；旧版恢复证据见 `releases/RECOVERY-20260824.md`。

## 使用边界

本项目面向行人的辅助避障，不是完整的道路导航系统，也不能替代视力、导盲杖、专业无障碍设备或人工判断。单目深度会受暗光、透明/反光物体、细杆、运动模糊、遮挡和模型域偏移影响；在楼梯、车流和复杂路口等高风险场景中必须保留其他安全手段。

## 许可与引用

### 代码许可

本项目源代码采用 **GNU Affero General Public License v3.0（AGPL-3.0-only）**，
Copyright (C) 2026 AkiAki-7230。完整条款见根目录 [`LICENSE`](LICENSE)。

### 模型许可

`app/src/main/assets/yolo26n_depth.param`、`yolo26n_depth.bin` 及元数据由
Ultralytics YOLO26n-depth 导出，遵循 **AGPL-3.0**；训练配置记录在
`yolo26n_depth_metadata.yaml`。公开分发或对外提供包含该权重的应用时，
需同时履行 AGPL-3.0 的相应义务。

### 第三方组件

| 组件 | 版本 | 许可 |
| --- | --- | --- |
| NCNN | 随 `third_party/ncnn` 提供 | BSD-3-Clause |
| OpenCV | 4.10.0（需自行补齐，见构建章节） | Apache-2.0 |
| AndroidX / CameraX | 见 `app/build.gradle` | Apache-2.0 |

### 引用

若在论文、报告或课程材料中引用本工作，可使用：

> DepthMobile：面向行人辅助避障的结构化实时等深线图（RTIG）原型，2026。
