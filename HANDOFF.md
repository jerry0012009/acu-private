# ACU 技术研究报告交接

交接日期：2026-11-29。当前工作是完善技术研究报告与后续验证方案，聚焦 Public ACU 自动路由、Private ACU 跨任务学习及会话内干预。报告面向技术伙伴与学术讨论，另有一套独立的影视制作客户手册。

## 在新账号继续

1. 下载本目录的 `HANDOFF.md` 及 `assets/`，或把本页 URL 发给新的 Agent。
2. 从原账号下载 `ACU_Handoff_Private.zip`，在新账号的项目中上传。包内的当前稿、页级文本与备注、参考资料和审批范围以 `START_HERE.md` 与清单为准。
3. 给新 Agent 留下这条首轮指令：

> 继续《ACU 技术研究报告》。先读取交接文档和我上传的迁移包，以其中的当前稿为母稿。核对 P4–P7 和资料清单。P7 沿用建筑→点云汽车的「主体复原真实结构，背景交代空间与透视」规则。不要把示意写成实际用户原话、已完成实测或用户验收。完成核对后，优先列出同一 Skill 跨任务复用所缺的证据，并从材料里定位可以补齐的记录。

原稿入口及引用资料索引随迁移包提供。跨账号读取由原页面权限决定，迁移包提供独立的接续路径。

## 仓库与入口

| 仓库 | 职责 | 访问 |
|---|---|---|
| [acu-runtime](https://github.com/jerry0012009/acu-runtime) | 桌面端接入与配置。Runtime 通过本机 Magpie 配置既有 Agent | 公开 |
| [acu-frontend](https://github.com/jerry0012009/acu-frontend) | 控制台、New API 网关、鉴权、计费与管理界面 | 公开 |
| [acu-router](https://github.com/jerry0012009/acu-router) | 自动选模与选线路、Observer/Advisor 编排、学习证据核验和转交 | 私有，需 GitHub 权限 |
| [acu-private](https://github.com/jerry0012009/acu-private) | Acontext Core、Learning Space、蒸馏、Skill 写入 | 公开 |

- P4 四仓关系。Runtime 负责桌面配置。Agent 的推理请求进入 Frontend 网关，路由到 Router。Router 在执行模型外编排观察与干预，并向 Private 传学习材料、召回 Skill。
- P5 Public ACU。先按预估质量、调用费用与候选偏好选模型和推理档位，再按上游成本、延迟与可靠性选同一模型的供应商/线路。图来自企业介绍中的质量曲线。内部稿应按当前代码和可配置策略校验默认权重。
- P6 Learning。Router 在收到新用户输入或图像反馈时筛证据和去重。Acontext 跟踪的任务结束后可进入蒸馏，并判断是否值得写入 Skill。后续由 Observer 检索，Advisor 生成建议。应把建议生成、送达、采纳和验收视为不同事件。
- P7 跨任务学习。以建筑镜头的画面分工归纳 Skill。**主体要复原真实结构，背景要提供空间基底和透视关系。** 用两套提示词标准和验收项表达。点云汽车示意保留车身轮廓、轮距和轮拱，背景只保留少量地面线。底栏另有 WorkBuddy 夜景封面实际召回团队用光经验的记录。
- P7 插图、初始要求和修改措辞是重构示意。建筑原始提示词与修订回执尚未取得。汽车是跨任务应用示意。WorkBuddy 用光是独立的实际召回记录。

### P7 配图（示意）

| 建筑初稿 | 建筑修订 | 点云汽车的新任务 |
|---|---|---|
| ![背景网格抢主体](assets/building-dense.jpg) | ![背景减线，主体保留高密点阵](assets/building-sparse.jpg) | ![汽车结构为主，背景保留少量透视线](assets/vehicle-transfer.jpg) |

### 建议先核对的代码

- [团队复盘、视听语言蒸馏与 Skill 写入规则](https://github.com/jerry0012009/acu-private/blob/main/acontext-core-inspection/acu_learning_prompts.py#L604-L741)
- [多模态蒸馏如何打包图像和文字](https://github.com/jerry0012009/acu-private/blob/main/acontext-core-inspection/patch_film_multimodal_distillation.py)
- 以下需私有 Router 访问权限：[学习入口与编排](https://github.com/jerry0012009/acu-router/blob/main/src/alpha/processor.ts#L1524)、[图文证据核验](https://github.com/jerry0012009/acu-router/blob/main/src/alpha/team-learning.ts#L56)、[图像反馈关联原提示词](https://github.com/jerry0012009/acu-router/blob/main/src/alpha/server.ts#L1962-L1998)、[WorkBuddy 用光召回记录](https://github.com/jerry0012009/acu-router/blob/main/docs/operations/2026-11-14-creative-grounding.md)。

## 下一步按优先级推进

1. **先核对现行稿的页序。** 本次读取现行稿有 30 张，P7 之后存在一张旧的胎痕示例。它与用户要求的案例替换不一致。先保留迁移源稿，确认是否为备份页后，在工作副本移除或移入附录。
2. **补 P7 的同一 Skill 跨任务证据。** 从建筑的原始任务拿到提示词、参考图及用途、出图版本和实际修改/验收记录。固定该 Skill 后，以留出的新主体做带/不带 Skill 的同模型同条件对照。记录实际命中、提示词补入、交付变化和盲评。分开评估主体还原与背景空间信息。当前实现会复盘已有可用证据。自动找回完整版本链及自动对照重跑仍是后续工程项。
3. **推进长期私有决策模型。** 用严格冻结的任务级切分区分已有运行机制与拟训练类 Jev 模型。建议对照原生执行器、固定检索、现有闭环、仅替换单个高频判断节点四组，并预注册主指标与失败计分。SWE-Together、MemoryArena、线上试验和消费/产能账本的单位、版本、边界分别核对。短期实验可优先验证 Observer 的可监督判断。

公开目录附示意图与继续工作说明。完整报告、参考文件与逐页讲者备注在用户迁移包中。私有仓库访问由仓库管理员按新账号权限处理。
