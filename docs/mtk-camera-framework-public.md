# MediaTek Android Camera 框架与 Metadata（公开信息版，2025+ 优先）

> 边界（作者声明）：只用公开来源——Google 官方文档/AOSP 源码、MediaTek 官方公开文档与主线内核 patch、公开 device tree 清单与 SELinux policy、Qualcomm 官方公开文档。明确排除标注 confidential/proprietary 的 mtkcam 源码镜像与任何内部资料，不引用、不转述。
> 证据分级：**(a) 公开代码/文档直接确认**；**(b) 社区公开理解或检索结论**（含「未检索到」类否定结论）；**(c) 推断**，正文出现处逐处标注「推断」。访问日期：2026-12-17。
> 时效：手机侧坐标 Dimensity 9500（2025-09，Imagiq 1190）[S26]；Android 13 起新增 camera feature 只能经 AIDL HAL 使用、HIDL 仅兼容旧设备 [S27]；支持 Android 15 feature-combination 查询须实现 `ICameraDevice` v3（条件性要求，非 Android 15 通用门槛）[S28]；Android 16 FCM 202504 兼容矩阵列 provider AIDL 1–3 [S29]。内核公开命名仍为 ISP7.x/isp_7x [S11][S12]；camsys/seninf 主线为 2025-07 v2 patch series、imgsys 为 2025-05 v1，截至访问日未检索到后续版本或合并记录（检索结论，b）。2025 年以前的资料只在明确标注「旧资料，未经近两年复核」时保留。

## 1. 整体栈与数据流

AOSP 侧（a）：framework 监听 `ICameraProvider`、经 `getCameraIdList` 枚举设备、打开 `ICameraDevice` 会话，之后 `configureStreams` 配置流、`processCaptureRequest` 下发请求，HAL 经 `notify`/`processCaptureResult` 回调 [G1]。App 经 Camera2 与 framework 交互（a）[G1][G5]；「App→Binder→cameraserver 内 CameraService→CameraProviderManager」是 AOSP 实现结构（b，CameraService 源码可见 [S38]，[G1] 未逐项描述）。HAL 的 pipeline 模型是虚拟模型、不对应任何真实 ISP（a）[G1]；「HAL 以下不标准化」是据此的概括（推断，c）。

MTK 侧公开可见的只有外壳：`camerahalserver` 是 init daemon，SELinux domain `mtk_hal_camera`，为 `hal_camera` 的 HAL server domain，并可 binder 回调 `cameraserver`（a，社区携带的 sepolicy；文件内容多为历史规则，现行性为 b）[S30]。2026 年 Android 16 公开清单（MT6897，社区 device tree）含 `camerahalserver` 二进制、其 `.rc` 与 `manifest_cameraprovider.xml`——据此推断 provider 服务由该进程承载（推断，c）；device/session 逻辑所在进程，清单未显示。扩展服务为部分迁移状态（a，存在性层面）：`atms`/`bgservice`/`isphal` 出现 `_aidl@1.0-impl` 与 `-V1-ndk` 库，而 `ccap`/`frhandler`/`postproc`/`security` 仍为 `@1.0` HIDL 库；impl 库存在不等于服务已注册运行 [S31]。用户态 HAL 以大量二进制 .so 交付（a，存在性）；「主体」构成与内部实现无官方公开文档（b，检索结论）。IoT 侧官方口径（Genio 文档 v26.0）：sensor/ISP 驱动在 out-of-tree 仓库、V4L2 adapter 内核部分 source-released、middleware 与 camd 二进制交付（NDA）（a）[S10]；与 Android 侧形状是否一致为推断（c）。

```mermaid
flowchart TB
    APP["App (Camera2) (a)"] --> FW["Framework / CameraService (a/b)"]
    FW -->|枚举 ICameraProvider (a)| PROV["ICameraProvider AIDL (a)"]
    PROV -.->|推断: 由 camerahalserver 承载 (c)| HAL["camerahalserver (a)"]
    FW -->|configureStreams / processCaptureRequest (a)| HAL
    HAL -->|notify / processCaptureResult (a)| FW
    FW -->|result metadata + Image (a)| APP
    HAL -.->|内部编排无公开描述 (缺口)| KDRV["内核: imgsensor / camsys+seninf / imgsys (a)"]
    SEN["Sensor (a)"] --> KDRV
```

实线为公开确认的接口关系 [G1][S30]；虚线为推断或缺口。数据方向是 Sensor→内核/ISP→HAL→framework→App，控制方向相反；HAL 不直接把 buffer 交给 App，而是回给 framework [G1]。

## 2. 采集 pipeline：硬件语义（2025 主线 patch 实证）

能确认的是硬件块分工（ISP7.x/MT8188 代际），不是 HAL 内部 node 划分：

| 块 | 公开确认的职责 | 来源 |
|---|---|---|
| seninf | sensor↔ISP 桥：CSI 数据接收、stream 配置与 virtual channel 管理、参数控制与状态/中断处理，V4L2 支持 | [S12] 2025-07 v2 patch |
| camsys | 顶层 media device 驱动：sub-device 管理、DMA、request/buffer/pipeline 管理、streaming 控制与错误处理，聚合 interface/raw/yuv 子驱动；固件（CCD/SCP）组装 ISP 寄存器/CQ | [S12] |
| imgsys | **ISP Pass2，memory-to-memory 后处理**：TRAW/DIP/PQDIP/ME/WPE，TNR/SNR、锐化、缩放、旋转、MCNR 多帧合并；SCP 打包命令、CMDQ/GCE 下发 | [S11] 2025-05 patch |
| imgsensor | 内核 sensor 驱动 | [S10] |
| ccusys | 平台分界公开：mt6989+ 用 ccusys 的 `mtk_ccuv.ko`，mt6897 及更早用 remoteproc 的 `mtk_ccu.ko`；职责细节无公开描述 | [S17]（2024 仓库，结构未经近两年 OEM 复核） |
| cam_cal | 仅见模块存在性，职责无公开描述 | [S17] |

状态注意：camsys/seninf v2 cover letter 明说 firmware 接口「仍在开发与评审中」，binding 均为 `mt8188-*`（a）[S12]；截至访问日未检索到 v3 或合并记录（检索结论，b）。公开主线 patch 只见 ISP7.x/MT8188 目标；Dimensity 9500 代际对应的内核命名与驱动无公开来源，无法确认其主线状态（b）——上表是 ISP7.x 代际的公开语义，不能直接当 9500 的实现描述。

```mermaid
flowchart LR
    SEN["Sensor"] -->|MIPI CSI-2 (a)| SENINF["seninf<br/>路由/VC (a)"]
    SENINF --> RAWISP["RAW/YUV ISP 数据通路 (a)"]
    CAMSYS["camsys<br/>系统控制器: pipeline/buffer 管理 (a)"] -.->|控制 (a)| RAWISP
    RAWISP -->|video buffers (a)| MEM["内存帧 (V4L2)"]
    MEM -.->|拼接推断: 两 patch 未描述串联 (c)| IMGSYS["imgsys = Pass2<br/>DIP/TNR/缩放 (a)"]
    IMGSYS --> YUV["YUV buffers (a)"]
    SCP["SCP 协处理器<br/>组装寄存器/命令 (a)"] -.-> CAMSYS
    SCP -.-> IMGSYS
    JPEG["JPEG 编码: 独立设备/库存在性 (a)"]
```

注：imgsys 组件（TRAW/DIP/PQDIP/ME/WPE）不含 JPEG 编码器 [S11]；JPEG 为独立通路，仅有设备节点与库的存在性证据 [S30][S31]，不在上图数据流中拼接。camsys 是控制器而非数据通路块本身 [S12]；「实时通路」一词未见于 [S11][S12]，本文不使用该定性。RAW/YUV buffer 在 Android HAL 层落入何种 buffer 类型，公开 patch 未描述，图中不标注 gralloc。

社区长期说法「HAL 内部 policy 选 feature + feature pipe node graph」2025–2026 未检索到只引用公开代码的干净来源（检索结论，b；旧资料未复核），不进任何工具规则 [S14]。3A 算法在 HAL 内的模块形态与耦合方式无公开描述（b）；AOSP 只要求 3A 选定值回填 result metadata（a）[G1]。

ISP 营销代际：Imagiq 1090（Dimensity 9400，2024-10）、1190（9500，2025-09）[S26][S32]，与内核 isp7x 工程命名无公开对应关系，不做映射。

## 3. 每帧 request/result 流（HAL3 语义，a）

```mermaid
sequenceDiagram
    participant App
    participant FW as Framework/CameraService
    participant HAL as MTK HAL (camerahalserver)
    App->>FW: createCaptureRequest(template) + set keys
    FW->>HAL: processCaptureRequest(settings + output buffers, frameNumber)
    Note over HAL: 按接收顺序处理, 多 request 在飞
    HAL-->>FW: notify SHUTTER(frameNumber, timestamp) 与 processCaptureResult 先后不限
    HAL-->>FW: processCaptureResult(partial metadata) 可多次
    HAL-->>FW: processCaptureResult(buffers + release fence)
    Note over FW,App: SHUTTER 到达后才向 App 交付
    FW-->>App: onCaptureStarted / onCaptureProgressed / onCaptureCompleted
```

硬规则（Google 官方）[G1]：一个 request 对应一组 result 并封装全部配置；多 request 在飞、提交非阻塞、**严格按接收顺序处理**；metadata 按 frameNumber FIFO，buffer 按 stream 分别 FIFO、不同 stream 间可交错；同一 request 全部输出时间戳一致；除 3A 外全部状态封装在 request/result 里；`processCaptureRequest` 须阻塞到 HAL 准备好接收下一个 request；SHUTTER notify 与首个 `processCaptureResult` 的先后不限，但 SHUTTER 到达前结果不交付 App；fatal error 时 HAL 须先 cancel/complete 全部在飞 capture 再 notify，之后除 close 外的方法应返回 `-ENODEV` 或 `NULL`。App 侧回调名为 camera2 API 命名 [G5]。

错误与 flush 流（camera3.h 规格）[G3]：

```mermaid
flowchart TB
    REQ["一帧 request"] --> OK{"产出情况"}
    OK -->|正常| DONE["SHUTTER + partial/final result + buffers"]
    OK -->|部分 metadata 缺失| ER["notify ERROR_RESULT<br/>此后的 partial 被 framework 忽略"]
    OK -->|单个 buffer 失败| EB["buffer 状态 STATUS_ERROR<br/>+ notify ERROR_BUFFER (逐个)"]
    OK -->|整帧失败| EQ["全部 buffer STATUS_ERROR + 空 metadata<br/>+ notify ERROR_REQUEST<br/>不再单独发 ERROR_RESULT/BUFFER"]
    FLUSH["flush"] --> F1["已来不及取消的: 正常完成"]
    FLUSH --> F2["未处理的: ERROR_REQUEST + buffer 以 error 状态返回"]
    FLUSH --> F3["部分完成的: ERROR_RESULT/ERROR_BUFFER + SHUTTER<br/>不得用 ERROR_REQUEST"]
```

## 4. Metadata：Google 官方契约

Metadata 是 HAL3 的控制面：静态能力、每帧控制、每帧回读是同一套 tag/value 结构（`camera_metadata_t`），tag 定义权威来源是 AOSP `system/media/camera/docs/docs.html` [G6]。三类 metadata 不要混：

| 类 | 方向/时机 | 内容 | App 可见形态 |
|---|---|---|---|
| Static（characteristics） | HAL→framework，枚举时取得 | 能力、stream 配置、可用 key 清单、sensor/lens 物理参数 | `CameraCharacteristics`（对象不可变；API 32+ 个别 key 值可随设备状态变化，另有 session characteristics）[G5] |
| Request（settings） | framework→HAL，每帧 | 该帧全部控制：3A 模式、曝光/增益、crop、处理模式、统计开关 | `CaptureRequest` |
| Result（dynamic） | HAL→framework，每帧（可 partial） | 实际生效值、3A 状态、时间戳、统计输出 | `CaptureResult` / `TotalCaptureResult` |

```mermaid
flowchart LR
    HAL["HAL"] -->|枚举期: static characteristics| FW["Framework"]
    HAL -->|getVendorTags: vendor tag 声明| FW
    APP["App"] -->|读 characteristics / 可用 key 清单| FW
    APP -->|CaptureRequest (template 改 key)| FW
    FW -->|processCaptureRequest: settings + buffers| HAL
    HAL -->|notify SHUTTER / ERROR_*| FW
    HAL -->|processCaptureResult: partial x N + buffers| FW
    FW -->|合并 TotalCaptureResult 后交付| APP
```

### 4.1 Request metadata：framework 往里放什么、HAL 怎么收

- 来源：app 以 template（`constructDefaultRequestSettings`，HAL 提供各 use case 默认集）为底改 key，framework 组装后经 `processCaptureRequest` 把 settings metadata + output buffers 一起下发 [G1]。每帧下发的是完整一帧配置；「不存在增量更新语义」是据封装模型的推断（c）。
- 主要控制组（tag 名为 HAL 侧 `android.*` 形态，tag 全集以 [G7][G8] 为准）：

| 组 | 代表 tag | 说明 |
|---|---|---|
| 3A 总控 | `android.control.mode`、`aeMode`/`afMode`/`awbMode`、`aeRegions`/`afRegions`/`awbRegions`、`aeTargetFpsRange`、`aeExposureCompensation`、`aeLock`/`awbLock`、trigger（`afTrigger`/`aePrecaptureTrigger`） | 决定下面手动值是否被 3A 覆盖，见下表 |
| Sensor 手动 | `android.sensor.exposureTime`、`sensitivity`、`frameDuration`、`testPatternMode` | AE OFF 时 app 值生效；frameDuration 可为 0，HAL 须 clamp 到真实最小值并在 result 回报 [G2] |
| Lens/flash | `android.lens.focusDistance`、`aperture`、`filterDensity`、`opticalStabilizationMode`；`android.flash.mode` | AF 模式开启时 focusDistance 被 AF 覆盖 |
| Scaler | `android.scaler.cropRegion`、`android.control.zoomRatio` | 数字变焦；video stabilization 开启时 HAL 可改 cropRegion |
| 处理块 | `android.colorCorrection.*`、`tonemap.*`、`edge.mode`、`noiseReduction.mode`、`shading.mode`、`hotPixel.mode`、`distortionCorrection.mode` | 处理块大体遵循 OFF/FAST/HIGH_QUALITY 原则，个别块有 manual 模式、枚举不完全一致（demosaic/色彩校正/tonemap 不可关）[G1] |
| 统计/JPEG | `android.statistics.faceDetectMode`、`lensShadingMapMode`；`android.jpeg.*`（quality/orientation/GPS） | 统计是否生成由 request 开关决定 |

- 覆盖规则（官方表）[G1]：`aeMode=ON` 时 exposureTime/frameDuration/sensitivity 及 aperture/filterDensity（若支持）由 3A 控制、app 值忽略，`ON_AUTO_FLASH` 等另控制 flash.firingPower/firingTime/mode；`awbMode=WHITE_BALANCE_*` 时 colorCorrection.transform 由 AWB 控制；`afMode=FOCUS_MODE_*` 时 focusDistance 由 AF 控制；`control.mode=SCENE_MODE_*` 可覆盖上表所列全部参数且单项 3A 失效。**被覆盖不等于不回读**：3A 选定值必须写回 result。
- 合法性：未在 `availableRequestKeys` 或 vendor tag 清单中声明的 tag，HAL 不得消费；set 未声明 key 构成 invalid request [G7]。逐帧可变是默认预期；已知慢的包括 lens 物理移动，以及 stream 层面的分辨率/格式变更（非 request key）[G2]。

### 4.2 Result metadata：HAL 每帧必须回什么

- 内容：按 `availableResultKeys` 声明与 request 开关回读，典型包括最终生效参数（曝光/增益/frameDuration 的**实际值**，含 clamp/取整后的）、3A 状态（`android.control.aeState`/`afState`/`awbState`）、`android.sensor.timestamp`（首行曝光起始，ns 单调，与同帧所有 buffer 时间戳一致）、`android.sensor.rollingShutterSkew`、lens 状态、统计输出（faces、lensShadingMap 等）、`android.request.pipelineDepth` [G2][G3][G8]。实际值回读是硬要求：app 靠它知道 clamp 发生了没有、做 HDR burst 的下一帧决策 [G2]。timestamp 与 SHUTTER notify 的 timestamp 同为曝光起始时刻（a）；两者数值相等是据定义与同帧时间戳一致规则的推断（c）。
- Partial results：静态 tag `android.request.partialResultCount` 声明每帧拆几份，缺省按 1 处理即不拆分；每份 partial 用 distinct 的 `partial_result` 编号（1..count，最后一组等于 partialResultCount）；同一 key 不应在同一帧的多个 partial 里重复；framework 把各 partial 合并成 TotalCaptureResult，app 提前收到 partial（`onCaptureProgressed`）。官方推荐早知道的 metadata（如 AF 状态）先发，别等整条 pipeline [G3][G8]。
- 完整性：`availableResultKeys` 里声明的 tag 在 total result 中必须有 entry（数组型可为 0 元素）；未声明的 key app 读到为 null（vendor tag 除外，见 §4.4）[G7]。
- 错误路径 [G3]：metadata 产不出来 → 空 metadata + `notify(ERROR_RESULT)`，此后的 partial 全部被 framework 忽略（先前已发的 partial 不受影响）；部分 partial 缺失时同样用 `ERROR_RESULT`；单个 buffer 失败 → 该 buffer 状态 `STATUS_ERROR` + `ERROR_BUFFER`（逐个 notify，同 stream 内成功 buffer 保序）；整帧失败才用 `ERROR_REQUEST` 且不再单独发 `ERROR_RESULT`/`ERROR_BUFFER`，部分成功时禁用它。流程图见 §3。

### 4.3 Google/framework 怎么收、怎么验

- 收集：framework 归集 partial metadata + 各 stream buffer，SHUTTER 到达后才向 app 交付，合并出 TotalCaptureResult [G1][G3]；按 frameNumber 归集是实现层描述（b）。dumpsys media.camera 的具体字段以 AOSP main 源码为准、须容错解析 [S38]。
- 校验分三层（官方）[G6][G9]：

```mermaid
flowchart LR
    HAL["HAL 实现"] --> VTS["VTS: 直测 HAL 接口<br/>含 getVendorTags 返回"]
    HAL --> CTS["CTS: camera2 API 兼容性"]
    HAL --> ITS["Camera ITS (CTS Verifier): 功能正确性<br/>test_metadata / test_request_capture_match / test_jitter"]
    ITS --> GATE{"mandated 且未被<br/>属性/API/MPC gating 跳过?"}
    GATE -->|是| FAIL["失败即挂"]
    GATE -->|否| PASS["可失败不挂总结果"]
```

  - **VTS**：直测 HAL 接口；`getVendorTags` 的 VTS 用例断言返回 Status OK 并记录 section/tag 名 [G4]。更广覆盖范围以 VTS 测试清单为准，本文不逐项断言。
  - **CTS**：camera2 API 兼容性（CaptureRequest/CaptureResult/Characteristics 行为）。
  - **Camera ITS**（CTS Verifier）：功能正确性。`test_metadata` 查 characteristics 与 result 条目有效性（hardware level、rollingShutterSkew、frameDuration、timestampSource、croppingType、blackLevelPattern、pixel_pitch、FoV、hyperfocal 等须存在且合法，fast-FAIL）；`test_request_capture_match` 查曝光/增益 request 值与 result 回读逐帧一致；`test_jitter` 查 timestamp 抖动，`test_unified_timestamp` 查图像与运动传感器是否同一时间域 [G9]。
- 声明与实际不一致（available*Keys 与回读不符、timestamp 不单调、手动值回读对不上）会在相关 CTS/ITS 用例中失败，前提是该用例 mandated 且未被 gating 跳过 [G6][G9]。HAL3 规格权威文件是 `camera3.h`/`camera_common.h` + metadata `docs.html`，官方建议实现者逐行对照 [G6]。

### 4.4 HAL 层可以加什么：vendor tags

这是 metadata 层面唯一的扩展通道（vendor AIDL 服务是另一条非 metadata 通道，见 §1），规则如下：

```mermaid
flowchart TB
    DECL["Provider 实现 getVendorTags()<br/>返回 VendorTagSection 列表"] --> FW["Framework 枚举期取走并建 descriptor"]
    FW --> CAT{"vendor tag 是否写进<br/>available*Keys 清单?"}
    CAT -->|写进| CLS["按清单分类为 request / result / characteristics key"]
    CAT -->|不写| VIS["framework 使其在 app 可用 key 列表中可见"]
    CLS --> APP["App 可枚举 key 名与类型"]
    VIS --> APP
    APP -->|request 下发 vendor key| HAL["HAL 消费并回读"]
```

- **声明方式**：provider 实现 `ICameraProvider::getVendorTags()` 返回 `VendorTagSection` 列表——每 section 有 `sectionName` 和一组 tag（`tagId`、`tagName`、`tagType`，类型为 metadata 既有类型）[G4]。framework 实现上在枚举期先取 vendor tags 再读 characteristics（AOSP 实现观察，b）。旧形态包括 HIDL provider 的 `getVendorTags` 与 C API `get_metadata_vendor_tag_ops`。
- **命名/编号**：vendor tag ID 位于 `VENDOR_SECTION_START = 0x80000000` 起的 vendor 区段，内部分配受 framework/Google 保留段约束（如 Google HAL 保留 0x84000000 起）[G4]。section 名用自有命名空间避免冲突是惯例（b），引用来源未给出强制格式。
- **三处可用与分类**：vendor tag 可出现在 static characteristics、request、result；自 2017 年起可（为分类用途应）把 vendor tag 写进 `availableRequestKeys`/`availableResultKeys`/`availableCharacteristicsKeys` 清单，标明其属于哪一类 [G7]。不写进清单时，framework 使 vendor tag 在 app 的可用 key 列表中可见 [G7]。
- **可见性后果**：声明后第三方 app 可枚举这些 key 的名字（经 `getAvailableCaptureRequestKeys()` 等列表）[G7]；类型经 Key 对象可见（b）。名字本身不是隐藏通道；值语义不随声明公开（推断，c）。
- **规范义务与执法边界**：规范要求 HAL 不得消费/产出未在 available*Keys 或 vendor tag 清单中声明的 tag，set 未声明 key 构成 invalid request [G7]；不能占用 `android.*` 命名空间、不能改标准 tag 的类型/语义。framework 对 HAL 产出的未声明 tag 是否实际过滤、CTS 是否逐项校验，公开来源未给出保证，本文不断言（b）。

### 4.5 Static characteristics：HAL 声明、app 发现

HAL 在 static metadata 里声明（代表性清单，逐项以 [G5][G7][G8] 为准，部分条目为能力条件性）：`android.request.availableCapabilities`、`availableRequestKeys`/`availableResultKeys`/`availableCharacteristicsKeys` 三张清单、`android.scaler.streamConfigurationMap`（尺寸/格式，及最小帧间隔/stall 时长，见 StreamConfigurationMap API）、sensor 物理参数（pixelArraySize、activeArraySize、sensitivity/exposureTime 范围、timestampSource、blackLevelPattern）、lens 参数、3A 可用模式列表、`partialResultCount`、`pipelineMaxDepth` 等。app 经 `CameraManager.getCameraCharacteristics()` 取得对象，用 `getAvailableCaptureRequestKeys()`/`getAvailableCaptureResultKeys()`/`getKeys()` 发现可用 key；无 CAMERA 权限时部分 key 被扣留 [G5]。能力声明是契约：声明了的能力须与实际行为一致，ITS 按 camera 属性/API/MPC gating 测试 [G9]；具体能力到具体用例的对应链本文不逐项断言（b）。

### 4.6 落到 MTK：哪些是确定的、哪些不知道

- 确定（通用 HAL3 契约）：§4.1–4.5 的规则本身。MTK 声明了哪些能力/清单，就必须让实际行为与声明一致，否则相关 CTS/ITS（mandated 且未被 gating 跳过时）会挂；partial results、手动控制等为条件性契约，声明才生效。
- 公开可见的 MTK 特异面只有：`camerahalserver` 进程形态、扩展服务部分 AIDL 化（§1）[S30][S31]。
- 不知道：MTK 具体声明了哪些 vendor tag（名字本可在真机 app 枚举中看到，但公开资料无干净清单，本文不收录任何猜测的 tag 名）、partialResultCount 取值、3A 状态回读时序、内部 metadata 转换层实现。工具里 vendor tag 一律原样呈现、解释留用户本地规则。

## 5. 与 Qualcomm 的公开层面对照（简，注明口径）

口径说明：所引 Qualcomm 来源为 Linux/Dragonwing（IoT）公开文档 [S33][S34]，与 MTK 的 Android 手机 HAL 不是同一产品线，下表只比公开文档层面能确认的，不做跨线等同。

| 维度 | Qualcomm（Linux/Dragonwing 公开文档） | MediaTek（Android + 主线 patch） |
|---|---|---|
| 内部框架公开度 | 公开页提及 CHI-CDK 与 CamX downstream DTBO [S34]；其余架构细节未在所引公开页出现 | 内部框架无官方公开文档（检索结论，b） |
| 数据通路公开语义 | IFE 可实时亦可 offline（公开页提及，本文未逐项核实节点划分，b） | camsys 控制器 + RAW/YUV ISP 通路 / imgsys=Pass2 后处理，2025 主线 patch 实证 [S11][S12] |
| 内核公开度 | 下游 CamX 通路 + 上游 CAMSS V4L2/libcamera raw 通路（stream-cameras 子页）[S33] | camsys/seninf/imgsys 主线 patch（未检索到合并）+ 公开模块仓库 [S11][S12][S17] |
| Metadata 契约 | 若同为 Android HAL3 实现，则与 MTK 契约相同（推断，c）；双方 vendor tag 清单均未见公开（检索结论，b） | 同左 |

## 6. 对 adb-camera-doctor 的公开安全检测（简）

内置只用公开信息，能力边界如实标注：

```mermaid
flowchart LR
    LOG["adb log / dumpsys / ps / getprop"] --> STAGE["阶段归类 (拟): open/configure/capture/close<br/>各阶段稳定公开字段待逐项核实"]
    LOG --> PROC["进程盘点: camerahalserver 存活/重启<br/>request 卡住需帧进度或超时判据"]
    LOG --> CLUE["平台线索: getprop/公开模块名<br/>标注线索非确认 (推断)"]
    STAGE --> REP["报告: 证据存在才判 observed"]
    PROC --> REP
    CLUE --> REP
```

(1) 阶段归类是设计目标：拟用公开 log tag + dumpsys 字段重建 open→configure→capture→close；各阶段是否有稳定公开字段须逐项核实，flush 阶段在 [G1] 序列中无对应描述。(2) 进程盘点能区分 HAL 进程死亡/重启；「request 卡住」仅靠进程信息无法与空闲区分，需另加帧进度或超时判据（推断，c）。(3) 平台线索为推断，标注线索非确认。
Metadata 异常的公开可检边界：若 log/dumpsys 中出现 result 缺失、ERROR_RESULT、SHUTTER 后长时间无 result 等事件，可按阶段归类，但其在 adb 输出中的可见性未经公开来源保证（b）。timestamp 单调性、partial 完整性、回读一致性无公开稳定的 adb 字段可检，工具不假装能检；可靠检查需 app 层 CaptureResult 采集。
必须留用户本地规则的：一切 vendor log tag/错误码、vendor metadata 语义、内部 node/feature 名。仓库样本一律合成标注。

## 7. 信息缺口

- HAL 内部 pipeline/node 划分、policy 逻辑、3A 耦合、HAL→内核驱动的编排方式：无官方公开描述（检索结论，b）。
- MTK vendor tag 清单、partialResultCount 等具体取值：公开资料无干净来源（b）。扩展 HAL 的存在性与部分迁移状态公开（§1），职责无公开描述。
- Dimensity 9500 代际内核模块/节点形态：未检索到该代际的 OEM 官方公开仓库（b）；主线公开 patch 只见 MT8188 目标的 ISP7.x v2（2025-07），未检索到合并记录（b）。
- CCU/APU：仅见模块/设备节点/固件文件名与平台分界（ccusys 平台分界 [S17]、`ccu_device`/`apusys_device` 等访问权限 [S30]、degas 清单中的固件文件 [S31]），职责无公开描述。

## 8. 来源（访问日期 2026-12-17）

Google 官方（metadata 专节主要依据）：
- [G1] AOSP HAL subsystem / HAL3 requests（活文档，页面更新戳 2026-12-16）: https://source.android.com/docs/core/camera/camera3_requests_hal
- [G2] AOSP Metadata and controls（活文档）: https://source.android.com/docs/core/camera/camera3_metadata
- [G3] AOSP camera3.h 规格与 callback/flush 语义（HAL 规格头文件；partial/error 规则出自该规格）: https://android.googlesource.com/platform/hardware/libhardware/+/refs/heads/main/include_all/hardware/camera3.h
- [G4] AOSP AIDL provider getVendorTags 与 VTS 测试（活源码）: https://android.googlesource.com/platform/hardware/interfaces/+/f006abf589/camera/provider/aidl/vts/VtsAidlHalCameraProvider_TargetTest.cpp ；vendor 区段起始与 Google 保留段见: https://android.googlesource.com/platform/hardware/google/camera/+/68561c5033ca2259a5c04ec5e1027a6048895dd9/common/hal/common/vendor_tag_defs.h
- [G5] Android Developers CameraCharacteristics API 参考（活文档）: https://developer.android.com/reference/android/hardware/camera2/CameraCharacteristics.html
- [G6] AOSP Test camera HAL（CTS/VTS/ITS 分工与规格文件清单，活文档）: https://source.android.com/docs/compatibility/cts/camera-hal
- [G7] Camera metadata 定义（`system/media/camera/docs/docs.html`，available*Keys 与 vendor tag 规则出自该定义，含 2017 年允许 vendor tag 写进 available 清单的变更）——AOSP 源码树内文件，经 [G1] 引用。
- [G8] Android Developers CameraMetadata / CaptureResult API 参考（活文档）: https://developer.android.com/reference/android/hardware/camera2/CameraMetadata.html
- [G9] AOSP Camera ITS tests 清单（test_metadata / test_request_capture_match / test_jitter 等，活文档）: https://source.android.com/docs/compatibility/cts/camera-its-tests

MTK 与其他：
- [S10] MediaTek Genio 官方文档（IoT Yocto v26.0）: https://genio.mediatek.com/doc/iot-yocto/latest/sw/yocto/app-dev/camera/camera-g1200-evk.html
- [S11] 主线 patch：ISP7 ImgSys=Pass2（2025-05-24）: https://lore.kernel.org/lkml/20250524115144.3832748-4-olivia.wen@mediatek.com/T/
- [S12] 主线 patch v2：camsys/seninf（2025-07-07，目标 MT8188）: https://lore.kernel.org/linux-arm-kernel/20250707013154.4055874-7-shangyao.lin@mediatek.com/T/
- [S14] 社区 feature pipe 说法（无日期，旧资料未复核，仅记录存在）: https://www.iopenv.com/VB5QQYUQJ/MTK-EIS-
- [S17] Motorola 公开 mtkcam 内核模块仓库（2024-07 创建、Android 14 分支，结构未经近两年 OEM 复核）: https://github.com/MotorolaMobilityLLC/vendor-mediatek-kernel_modules-mtkcam
- [S26] Dimensity 9500 发布（2025-09-22，Imagiq 1190）: https://www.mediatek.com/press-room/mediatek-dimensity-9500-unleashes-best-in-class-performance-ai-experiences-and-power-efficiency-for-the-next-generation-of-mobile-devices
- [S27] AOSP Camera HAL AIDL 化说明（活文档）: https://source.android.google.cn/devices/camera/camera3
- [S28] AOSP stream configurations / Android 15 feature-combination、ICameraDevice v3（活文档）: https://source.android.com/docs/core/camera/stream-config
- [S29] Android 16 FCM 202504 兼容矩阵（provider AIDL 1–3 出自 compatibility_matrix.202504.xml）: https://source.android.com/docs/core/architecture/vintf/fcm
- [S30] LineageOS sepolicy_vndr mtk_hal_camera.te（lineage-23.2；社区 policy，内容多为历史规则）: https://raw.githubusercontent.com/LineageOS/android_device_mediatek_sepolicy_vndr/lineage-23.2/base/vendor/mtk_hal_camera.te
- [S31] Xiaomi 14T degas（MT6897）Android 16 proprietary-files（社区非官方）: https://raw.githubusercontent.com/degas-developers/android_device_xiaomi_degas/lineage-23.2/proprietary-files.txt
- [S32] Dimensity 9400 发布报道（2024-10-09，Imagiq 1090）: https://www.thehindu.com/sci-tech/technology/internet/mediatek-announces-new-dimensity-9400-flagship-mobile-processor-for-edge-ai-and-gaming/article68735403.ece/amp/
- [S33] Qualcomm Linux Camera Guide（2025-10-15 版，含 stream-cameras 子页 CAMSS/libcamera）: https://docs.qualcomm.com/bundle/publicresource/topics/80-70022-17
- [S34] Dragonwing Camera Addendum（2026-10-09 更新）: https://dragonwingdocs.qualcomm.com/Technologies/Camera/camera-addendum-overview
- [S38] AOSP main CameraService.cpp（活源码）: https://cs.android.com/android/platform/superproject/main/+/main:frameworks/av/services/camera/libcameraservice/CameraService.cpp
