# MediaTek Android Camera 框架与 Metadata（公开信息版，2025+ 优先）

> 边界：只用公开来源——Google 官方文档/AOSP 源码、MediaTek 官方公开文档与主线内核 patch、公开 device tree 清单与 SELinux policy、Qualcomm 官方公开文档。明确排除标注 confidential/proprietary 的 mtkcam 源码镜像与任何内部资料，不引用、不转述。
> 证据分级：**(a) 公开代码/文档确认**；**(b) 社区公开理解**；**(c) 推断**。访问日期：2026-12-17。
> 时效：手机侧坐标 Dimensity 9500（2025-09，Imagiq 1190）[S26]；Android 15/16、camera HAL 已 AIDL 化、ICameraDevice v3 为 Android 15 feature-combination 要求 [S27][S28]；内核公开命名仍停在 ISP7.x，camsys/seninf 主线驱动截至 2025-07 为 v2 patch series、未见合并 [S12]。2025 年以前的资料只在明确标注「旧资料，未经近两年复核」时保留。

## 1. 整体栈与数据流

AOSP 侧（a）：App 经 Camera2 → Binder → `cameraserver` 内 CameraService → CameraProviderManager 枚举 vendor provider → AIDL HAL（Android 13 起新 feature 只在 AIDL HAL，HIDL 仅兼容旧设备；Android 16 FCM 202504 允许 provider AIDL 1–3）[S27][S29]。标准化边界就是 HAL：HAL 以下驱动/ISP/sensor 总线不标准化 [G1]。

MTK 侧公开可见的只有外壳：camera HAL 以独立进程 `camerahalserver` 运行（SELinux domain `mtk_hal_camera`，社区 sepolicy lineage-23.2 分支该文件最近提交 2026-04，b）[S30]；2026 年 Android 16 公开清单（MT6897，社区 device tree）显示 provider/device 逻辑在该进程内、另有一组已 AIDL 化的 `vendor.mediatek.hardware.camera.*` 扩展服务（a，存在性层面）[S31]。用户态 HAL 主体以二进制 .so 集合交付，内部实现无官方公开文档——本文不做库清单解读。IoT 侧官方口径（Genio 文档 v26.0，2026；芯片为 2022/2023 代际）同样是「内核驱动开源/半开源、用户态 middleware 二进制私有（NDA）」[S10]，与 Android 侧形状一致（c）。

```mermaid
flowchart TB
    APP["App (Camera2)"] -->|Binder ICameraService| CS["cameraserver / CameraService (a)"]
    CS -->|CameraProviderManager 枚举| PROV["ICameraProvider AIDL (a)"]
    PROV --> HAL["camerahalserver 进程内 MTK provider/device (a/b)"]
    CS -->|configureStreams / processCaptureRequest| HAL
    HAL -->|processCaptureResult / notify 回调| CS
    HAL -.->|内部编排无公开描述 (缺口)| KDRV["内核: imgsensor / camsys+seninf / imgsys (a)"]
    KDRV --> ISP["ISP 硬件: 实时通路 + Pass2 后处理 (a)"]
    ISP --> SEN["Sensor (a)"]
    HAL -->|output buffers + result metadata| APP
```

实线为公开确认的接口关系 [G1][S30][S31]；虚线段（HAL 如何驱动内核模块）无公开描述，是本文最大的信息缺口，见 §7。

## 2. 采集 pipeline：硬件语义（2025 主线 patch 实证）

能确认的是硬件块分工，不是 HAL 内部 node 划分：

| 块 | 公开确认的职责 | 来源 |
|---|---|---|
| seninf | sensor↔ISP 桥：数据路由、stream 配置、virtual channel，V4L2 控制 | [S12] 2025-07 v2 patch |
| camsys | 顶层 media device：sub-device/DMA/request/buffer/pipeline/错误处理，聚合 interface/raw/yuv 子驱动；SCP 固件组装 ISP 寄存器 | [S12] |
| imgsys | **ISP Pass2，memory-to-memory 后处理**：TRAW/DIP/PQDIP/ME/WPE，TNR/SNR、锐化、缩放、旋转、MCNR 多帧合并；SCP 打包命令、CMDQ/GCE 下发 | [S11] 2025-05 patch |
| imgsensor | 内核 sensor 驱动 | [S10][S17] |
| ccusys/cam_cal | 模块存在性公开，职责细节无公开描述 | [S17]（2024 仓库，结构未经近两年 OEM 复核） |

状态注意：camsys/seninf v2 cover letter 明说 firmware 接口「仍在开发与评审中」，目标 SoC 为 MT8188（Chromebook 级），截至 2026-12 未见 v3 或合并记录 [S12]。即：**新平台（9500 代际）的 camera 内核驱动在主线基本看不到**，上表是 ISP7.x 代际的公开语义，不能直接当 9500 的实现描述。

```mermaid
flowchart LR
    SEN["Sensor"] -->|MIPI CSI (c: 通用)| SENINF["seninf<br/>路由/VC (a)"]
    SENINF --> CAMSYS["camsys 实时通路<br/>raw/yuv pipeline (a)"]
    CAMSYS -->|RAW stream| BUF1["Gralloc buffers"]
    CAMSYS -->|中间帧写内存 (c)| MEM["内存帧"]
    MEM --> IMGSYS["imgsys = Pass2<br/>DIP/TNR/缩放 (a)"]
    IMGSYS --> BUF2["YUV/JPEG buffers"]
    BUF1 --> APP["Framework/App"]
    BUF2 --> APP
    SCP["SCP 协处理器<br/>组装寄存器/命令 (a)"] -.-> CAMSYS
    SCP -.-> IMGSYS
```

社区长期说法「HAL 内部 policy 选 feature + feature pipe node graph」2025–2026 无只引用公开代码的干净来源，标注旧资料未复核（b），不进任何工具规则 [S14]。3A 算法在 HAL 内的模块形态与耦合方式无公开描述；AOSP 只要求 3A 选定值回填 result metadata（a）[G1]。

ISP 营销代际：Imagiq 1090（Dimensity 9400，2024-10）、1190（9500，2025-09）[S26][S32]，与内核 isp7x 工程命名无公开对应关系，不做映射。

## 3. 每帧 request/result 流（HAL3 语义，a）

```mermaid
sequenceDiagram
    participant App
    participant FW as CameraService
    participant HAL as MTK HAL (camerahalserver)
    App->>FW: createCaptureRequest(template) + set keys
    FW->>HAL: processCaptureRequest(settings metadata + output buffers, frameNumber)
    Note over HAL: 按序处理, 多 request 在飞, FIFO
    HAL-->>FW: notify SHUTTER(frameNumber, timestamp)
    HAL-->>FW: processCaptureResult(partial metadata 子集) 可多次
    HAL-->>FW: processCaptureResult(buffers + release fence)
    FW-->>App: onCaptureStarted / onCaptureProgressed(partial)
    FW-->>App: onCaptureCompleted(TotalCaptureResult) + Image
```

硬规则（Google 官方）[G1][G3]：request 一帧一个、封装全部配置，多 request 在飞、提交非阻塞、**严格按接收顺序处理**；result 与 request 同序（FIFO，含 stream buffer）；同一 request 所有输出时间戳一致；除 3A 外全部状态封装在 request/result 里；`processCaptureRequest` 须阻塞到 HAL 准备好接收下一个 request；SHUTTER notify 前结果不交付 app；fatal error 后 HAL 须先 cancel/complete 全部在飞 capture 再 notify，之后除 close 外返回 -ENODEV。

## 4. Metadata：Google 官方契约

Metadata 是 HAL3 的控制面本体：静态能力、每帧控制、每帧回读全是同一套 tag/value 结构（`camera_metadata_t`），tag 定义权威来源是 AOSP `system/media/camera/docs/docs.html`（由 `metadata_definitions.xml` 生成）[G6][G7]。三类 metadata 不要混：

| 类 | 方向/时机 | 内容 | App 可见形态 |
|---|---|---|---|
| Static（characteristics） | HAL→framework，枚举时一次 | 能力、stream 配置、可用 key 清单、sensor/lens 物理参数 | `CameraCharacteristics`（不可变）[G5] |
| Request（settings） | framework→HAL，每帧 | 该帧全部控制：3A 模式、曝光/增益、crop、处理模式、统计开关 | `CaptureRequest` |
| Result（dynamic） | HAL→framework，每帧（可 partial） | 实际生效值、3A 状态、时间戳、统计输出 | `CaptureResult` / `TotalCaptureResult` |

### 4.1 Request metadata：framework 往里放什么、HAL 怎么收

- 来源：app 以 template（`constructDefaultRequestSettings`，HAL 提供各 use case 默认集）为底改 key，framework 组装后经 `processCaptureRequest` 把 settings metadata + output buffers 一起下发 [G1]。HAL 收到的就是完整一帧配置，不存在「增量更新」语义。
- 主要控制组（tag 名为 HAL 侧 `android.*` 形态）[G1][G2]：

| 组 | 代表 tag | 说明 |
|---|---|---|
| 3A 总控 | `android.control.mode`、`aeMode`/`afMode`/`awbMode`、`aeRegions`/`afRegions`/`awbRegions`、`aeTargetFpsRange`、`aeExposureCompensation`、`aeLock`/`awbLock`、trigger（`afTrigger`/`aePrecaptureTrigger`） | 决定下面手动值是否被 3A 覆盖，见下表 |
| Sensor 手动 | `android.sensor.exposureTime`、`sensitivity`、`frameDuration`、`testPatternMode` | AE OFF 时 app 值生效；frameDuration 可为 0，HAL 须 clamp 到真实最小值并在 result 回报 [G2] |
| Lens/flash | `android.lens.focusDistance`、`aperture`、`filterDensity`、`opticalStabilizationMode`；`android.flash.mode` | AF 模式开启时 focusDistance 被 AF 覆盖 |
| Scaler | `android.scaler.cropRegion`、`android.control.zoomRatio` | 数字变焦；video stabilization 开启时 HAL 可改 cropRegion |
| 处理块 | `android.colorCorrection.*`、`tonemap.*`、`edge.mode`、`noiseReduction.mode`、`shading.mode`、`hotPixel.mode`、`distortionCorrection.mode` | 每块 OFF/FAST/HIGH_QUALITY（demosaic/色彩校正/tonemap 不可关）[G1] |
| 统计/JPEG | `android.statistics.faceDetectMode`、`lensShadingMapMode`；`android.jpeg.*`（quality/orientation/GPS） | 统计是否生成由 request 开关决定 |

- 覆盖规则（官方表）[G1]：`aeMode=ON*` 时 exposureTime/frameDuration/sensitivity/aperture/filterDensity 由 3A 控制、app 值忽略；`awbMode=WHITE_BALANCE_*` 时 colorCorrection.transform 由 AWB 控制；`afMode=FOCUS_MODE_*` 时 focusDistance 由 AF 控制；`control.mode=SCENE_MODE_*` 可覆盖全部且单项 3A 失效。**被覆盖不等于不回读**：3A 选定值必须写回 result。
- 合法性：app 只能 set `availableRequestKeys` 里声明的 key（vendor key 经 vendor tag 通道，见 §4.4）；未声明的 request tag HAL 不得消费 [G7]。逐帧可变是默认预期，改分辨率/格式、lens 物理移动是已知慢控制 [G2]。

### 4.2 Result metadata：HAL 每帧必须回什么

- 内容：最终生效参数（曝光/增益/frameDuration 的**实际值**，含 clamp/取整后的）、3A 状态（`android.control.aeState`/`afState`/`awbState`）、`android.sensor.timestamp`（首行曝光起始，ns 单调；与同帧所有 buffer 时间戳一致、且须与 SHUTTER notify 的 timestamp 相同）、`android.sensor.rollingShutterSkew`、lens 状态（`android.lens.state`/`focusDistance` 实际值）、统计输出（faces、lensShadingMap 等，按 request 开关）、`android.request.pipelineDepth` [G2][G3][G8]。实际值回读是硬要求：app 靠它知道 clamp 发生了没有、做 HDR burst 的下一帧决策 [G2]。
- Partial results：静态 tag `android.request.partialResultCount` 声明每帧拆几份（默认 1=不支持）；每份 partial 用 1..count 的 distinct `partial_result` 编号，**同一 key 不得在同一帧的多个 partial 里重复**；framework 把各 partial 合并成 TotalCaptureResult，app 提前收到 partial（`onCaptureProgressed`）。官方明确推荐：早知道的 metadata（如 3A 状态）先发，别等整条 pipeline [G3][G8]。
- 完整性：`availableResultKeys` 里声明的 tag 每帧必须有 entry（数组型可为 0 元素）；未声明的 key app 读到恒为 null [G7]。
- 错误路径 [G3]：metadata 产不出来 → 空 metadata + `notify(ERROR_RESULT)`，此后该帧 partial 全部被 framework 忽略；单个 buffer 失败 → `ERROR_BUFFER`（失败 buffer 可乱序返回，成功 buffer 必须保序）；整帧失败才用 `ERROR_REQUEST`，部分成功时禁用它。

### 4.3 Google/framework 怎么收、怎么验

- 收集：CameraService 按 frameNumber 归集 partial metadata + 各 stream buffer，SHUTTER 到达后才向 app 交付；合并出 TotalCaptureResult [G1][G3]。dumpsys media.camera 里有 `== Vendor tags: ==`、active client、service events log 等段（字段以 AOSP main 源码为准，容错解析）[S38]。
- 校验分三层（官方）[G6][G9]：
  - **VTS**：直测 HAL 接口（AIDL provider/device），含 getVendorTags 返回、discovery/configuration/streaming。
  - **CTS**：camera2 API 兼容性（CaptureRequest/CaptureResult/Characteristics 行为）。
  - **Camera ITS**（CTS Verifier）：功能正确性。`test_metadata` 查 characteristics 与 result 条目有效性（hardware level、rollingShutterSkew、frameDuration、timestampSource、croppingType、blackLevelPattern 等须存在且合法，fast-FAIL）；`test_request_capture_match` 查手动曝光/增益 request 值与 result 回读逐帧一致；`test_jitter`/`test_unified_timestamp` 查 timestamp 抖动与时间域 [G9]。
- 换句话说 metadata 写错不是「app 读不到」这么轻：available*Keys 声明与实际回读不一致、timestamp 不单调/与 buffer 不一致、手动值回读对不上，都会在 CTS/ITS 直接挂。HAL3 规格权威文件就是 `camera3.h`/`camera_common.h` + metadata `docs.html`，官方要求实现者逐行对照 [G6]。

### 4.4 HAL 层可以加什么：vendor tags

这是 HAL 唯一合法的 metadata 扩展通道，规则（官方）[G4][G7]：

- **声明方式**：provider 实现 `ICameraProvider::getVendorTags()` 返回 `VendorTagSection` 列表——每 section 有 `sectionName`（反域名命名空间，如 `com.vendor.xxx`）和一组 tag（`tagId`、`tagName`、`tagType`）。framework 在枚举期就取走并建 descriptor（须在第一次读 static metadata 之前，因为 static 里可能含 vendor key）；VTS 直接测该接口返回 [G4]。旧 HIDL/`get_vendor_tag_ops` 是同一机制的前身形态。
- **命名/编号**：vendor tag ID 在 `VENDOR_SECTION_START = 0x80000000` 以上的 vendor 区段内由厂商自分配；section 名用自有反域名，避免与 `android.*` 及其他厂商冲突 [G4]。类型只能用 metadata 既有类型（byte/int32/int64/float/double/rational 等）。
- **三处可用**：vendor tag 可出现在 static characteristics（vendor extension characteristics）、request（app 下发私有控制）、result（HAL 回读私有状态）——出现在哪类由厂商定义，但**必须先声明**；未声明的 tag framework 不认识、app 也构造不出来。
- **与 available*Keys 的关系**：vendor tag **不得**写进 `availableRequestKeys`/`availableResultKeys`/`availableCharacteristicsKeys`；framework 单独按 vendor descriptor 校验，并把 vendor key 合并进 app 看到的 `getAvailableCaptureRequestKeys()` 等列表，key 名以 `com.` 前缀呈现 [G5][G7]。
- **可见性后果**：只要声明了，第三方 app 就能枚举到这些 key 的名字和类型（值语义不公开）。所以 vendor tag 不是隐藏通道——名字本身会暴露在 dumpsys 和 app 枚举里，设计时按「名字公开、语义私有」处理。
- **不能加的**：不能占用 `android.*` 命名空间、不能改标准 tag 的类型/语义、不能靠未声明 tag 与自家 app 私通（framework 会拦/丢弃不认识的 tag，且 CTS 按声明校验）。

### 4.5 Static characteristics：HAL 声明、app 发现

HAL 在 static metadata 里声明（a）[G5][G7]：`android.request.availableCapabilities`（能力契约，如 MANUAL_SENSOR、RAW、LOGICAL_MULTI_CAMERA）、`availableRequestKeys`/`availableResultKeys`/`availableCharacteristicsKeys` 三张清单、`android.scaler.streamConfigurationMap`（尺寸/格式/最小帧间隔/stall 时长）、sensor 物理参数（pixelArraySize、activeArraySize、sensitivity/exposureTime 范围、timestampSource、blackLevelPattern）、lens 参数、3A 可用模式列表、`partialResultCount`、`pipelineMaxDepth` 等。app 经 `CameraManager.getCameraCharacteristics()` 一次拿到不可变对象，用 `getAvailableCaptureRequestKeys()`/`getAvailableCaptureResultKeys()`/`getKeys()` 发现可用 key（含合并进来的 vendor key）；无 CAMERA 权限时部分 key 被扣留 [G5]。能力是契约：声明了 MANUAL_SENSOR 就必须让手动 tag 真生效并回读一致，ITS 按声明 gating 测试 [G9]。

### 4.6 落到 MTK：哪些是确定的、哪些不知道

- 确定（通用 HAL3，MTK 必须实现否则过不了 CTS/ITS）：§4.1–4.5 全部契约——request 覆盖规则、result 实际值回读、partial 语义、FIFO、vendor tag 声明机制、available*Keys 清单。
- 公开可见的 MTK 特异面只有：`camerahalserver` 进程形态、`vendor.mediatek.hardware.camera.*` 扩展服务已 AIDL 化 [S30][S31]。
- 不知道：MTK 具体声明了哪些 vendor tag（名字/类型本可在真机 dumpsys 的 Vendor tags 段或 app 枚举里看到，但公开资料无干净清单，本文不收录任何猜测的 tag 名）、partialResultCount 取值、3A 状态回读时序、内部 metadata 转换层实现。工具里 vendor tag 一律原样呈现、解释留用户本地规则。

## 5. 与 Qualcomm 的公开层面对照（2025–2026 口径，简）

| 维度 | Qualcomm | MediaTek |
|---|---|---|
| HAL 内部框架 | CamX+CHI/CHI-CDK 仍为下游架构，公开文档改称 Camera Core Software、细节进受限 Addendum [S33][S34] | 内部框架无官方公开文档 [S31] |
| 实时/离线 | IFE 实时 + CHI node 离线（公开提及）[S33] | camsys 实时 / imgsys=Pass2 离线，2025 主线 patch 实证 [S11][S12] |
| 内核公开度 | 双通路：闭源 CamX + 上游 CAMSS V4L2/libcamera（raw）[S33] | camsys/seninf/imgsys 主线 patch（未合并）+ 公开模块仓库 [S11][S12][S17] |
| Metadata 契约 | 与 MTK 相同：HAL3 + vendor tags（§4），差异只在各自声明的 vendor tag 集合（均不公开清单） | 同左 |

## 6. 对 adb-camera-doctor 的公开安全检测（简）

内置只用公开信息：(1) AOSP 阶段机——公开 log tag + dumpsys 字段重建 open→configure→capture→flush→close，按阶段归类故障 [S38]；(2) 进程盘点——`camerahalserver`/cameraserver 存活与 pid 变化，区分 HAL 死了 vs request 卡住 [S30][S31]；(3) 平台线索——getprop SoC 字段、公开模块名，标注线索非确认。
Metadata 异常中公开可检的：dumpsys Vendor tags 段原样摘录（名字公开、语义不解释）；result 缺失/ERROR_RESULT、SHUTTER 后长时间无 result、frameNumber 不连续等阶段机事件。timestamp 单调性、partial 完整性、回读一致性需要 app 层采集（CaptureResult），adb log/dumpsys 层面检不了，工具不假装能检。
必须留用户本地规则的：一切 vendor log tag/错误码、vendor metadata 语义、内部 node/feature 名。仓库样本一律合成标注。

## 7. 信息缺口

- HAL 内部 pipeline/node 划分、policy 逻辑、3A 耦合、HAL→内核驱动的编排方式：无官方公开描述。
- MTK vendor tag 清单、扩展 HAL（bgservice/isphal 等）职责、partialResultCount 等具体取值：公开资料无干净来源。
- Dimensity 9500 代际内核模块/节点形态：无 OEM 官方公开仓库；主线 camsys 仍停在 MT8188 目标的 v2 patch（2025-07）未合并。
- CCU 固件职责、APU-ISP 软件通路：只有模块名与营销词。

## 8. 来源（访问日期 2026-12-17）

Google 官方（metadata 专节主要依据）：
- [G1] AOSP HAL subsystem / HAL3 requests（活文档，页面更新戳 2026-12-16）: https://source.android.com/docs/core/camera/camera3_requests_hal
- [G2] AOSP Metadata and controls（活文档）: https://source.android.com/docs/core/camera/camera3_metadata
- [G3] AOSP camera3_capture_result / device ops 参考（HAL 规格头文件生成；页面本身旧，规格语义现行）: https://source.android.com/reference/hal/structcamera3__capture__result
- [G4] AOSP AIDL provider getVendorTags 与 VTS 测试（活源码）: https://android.googlesource.com/platform/hardware/interfaces/+/f006abf589/camera/provider/aidl/vts/VtsAidlHalCameraProvider_TargetTest.cpp ；vendor 区段起始值见 Google camera HAL 公开代码: https://android.googlesource.com/platform/hardware/google/camera/+/68561c5033ca2259a5c04ec5e1027a6048895dd9/common/hal/common/vendor_tag_defs.h
- [G5] Android Developers CameraCharacteristics API 参考（活文档）: https://developer.android.com/reference/android/hardware/camera2/CameraCharacteristics.html
- [G6] AOSP Test camera HAL（CTS/VTS/ITS 分工与规格文件清单，活文档）: https://source.android.com/docs/compatibility/cts/camera-hal
- [G7] Camera metadata 定义（`system/media/camera/docs/docs.html`，由 metadata_definitions.xml 生成；available*Keys 与 vendor tag 规则出自该定义）——经 [G1] 引用，AOSP 源码树内文件。
- [G8] Android Developers CameraMetadata / CaptureResult API 参考（partialResultCount、sensor.timestamp 语义，活文档）: https://developer.android.com/reference/android/hardware/camera2/CameraMetadata.html
- [G9] AOSP Camera ITS tests 清单（test_metadata / test_request_capture_match / test_jitter 等，活文档）: https://source.android.com/docs/compatibility/cts/camera-its-tests

MTK 与其他：
- [S10] MediaTek Genio 官方文档（IoT Yocto v26.0，2026-07-29；芯片 2022 代际）: https://genio.mediatek.com/doc/iot-yocto/latest/sw/yocto/app-dev/camera/camera-g1200-evk.html
- [S11] 主线 patch：ISP7 ImgSys=Pass2（2025-05-24）: https://lore.kernel.org/lkml/20250524115144.3832748-4-olivia.wen@mediatek.com/T/
- [S12] 主线 patch v2：camsys/seninf（2025-07-07，目标 MT8188，未合并）: https://lore.kernel.org/linux-arm-kernel/20250707013154.4055874-7-shangyao.lin@mediatek.com/T/
- [S14] 社区 feature pipe 说法（无日期，旧资料未复核，仅记录存在）: https://www.iopenv.com/VB5QQYUQJ/MTK-EIS-
- [S17] Motorola 公开 mtkcam 内核模块仓库（2024-07 创建、Android 14 分支，结构未经近两年 OEM 复核）: https://github.com/MotorolaMobilityLLC/vendor-mediatek-kernel_modules-mtkcam
- [S26] Dimensity 9500 发布（2025-09-22，Imagiq 1190）: https://www.mediatek.com/press-room/mediatek-dimensity-9500-unleashes-best-in-class-performance-ai-experiences-and-power-efficiency-for-the-next-generation-of-mobile-devices
- [S27] AOSP Camera HAL AIDL 化说明（活文档）: https://source.android.google.cn/devices/camera/camera3
- [S28] AOSP stream configurations / Android 15 feature-combination、ICameraDevice v3（活文档）: https://source.android.com/docs/core/camera/stream-config
- [S29] AOSP FCM 202504 兼容矩阵（Android 16，provider AIDL 1–3）: https://source.android.com/docs/core/architecture/vintf/fcm
- [S30] LineageOS sepolicy_vndr mtk_hal_camera.te（lineage-23.2，最近提交 2026-04；社区 policy）: https://raw.githubusercontent.com/LineageOS/android_device_mediatek_sepolicy_vndr/lineage-23.2/base/vendor/mtk_hal_camera.te
- [S31] Xiaomi 14T degas（MT6897）Android 16 proprietary-files（仓库创建 2026-09-10，社区非官方）: https://raw.githubusercontent.com/degas-developers/android_device_xiaomi_degas/lineage-23.2/proprietary-files.txt
- [S32] Dimensity 9400 发布报道（2024-10-09，Imagiq 1090）: https://www.thehindu.com/sci-tech/technology/internet/mediatek-announces-new-dimensity-9400-flagship-mobile-processor-for-edge-ai-and-gaming/article68735403.ece/amp/
- [S33] Qualcomm Linux Camera Guide（2025-10-15 版）: https://docs.qualcomm.com/bundle/publicresource/topics/80-70022-17
- [S34] Dragonwing Camera Addendum（2026-10-09 更新）: https://dragonwingdocs.qualcomm.com/Technologies/Camera/camera-addendum-overview
- [S38] AOSP main CameraService.cpp dumpsys 字段（活源码）: https://cs.android.com/android/platform/superproject/main/+/main:frameworks/av/services/camera/libcameraservice/CameraService.cpp
