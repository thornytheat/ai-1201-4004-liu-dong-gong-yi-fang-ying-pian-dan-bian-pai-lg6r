# 联映片单编排场景

从排片入口为四所到场学校检索借映拷贝，结合场次总时长给出联映推荐，并覆盖迟到退订、
必看题材缺失与部分授权三类边界。场景完全复用仓库引擎 M1–M6，不改动任何生产代码。

## 文件

| 文件 | 作用 |
|---|---|
| `fixture.json` | 联映档案：拷贝（含时长、点片票 `point_votes`、授权 `roles`、设备）、词典规则、退订事件 |
| `run_joint_program.py` | 走引擎召回/过滤链路，再做两套排法装箱与回执判定 |
| `report.json` | 最近一次运行的完整证据（候选池、过滤归因、两套排法、回执） |
| `../../tests/test_joint_screening.py` | 锁定本场景业务不变量的回归测试 |

运行：

```sh
.venv/bin/python -I scenarios/joint_screening/run_joint_program.py
.venv/bin/python -m pytest tests/test_joint_screening.py -q
```

## 业务规则到引擎模块的映射

| 任务要求 | 落点 |
|---|---|
| 从排片入口检索拷贝、词典改写（纪实→documentary 等） | M1 `screening_terms`，规则在 `fixture.json: rules` |
| 按发布时钟选择当前版本、迟到退订生效 | M2 `print_licenses`（`withdraw` 变更 + 半开时间裁剪） |
| 召回候选与来源证据 | M3 `genre_postings`（BM25，仅负责把合规拷贝带入候选池） |
| 场次/设备/窗口约束 | M4 `projection_windows`（16mm 拷贝因 `device-unavailable` 被拦） |
| 两套排法择优 | M5 `marquee_mix` 之上的装箱器：热门优先 vs 保小片 |
| 回执与待协调 | M6 `block_program` 的状态语义（`schedule-mobile-screening` / `manual-review`） |

点片票数 `point_votes` 是学生点片意愿的留痕字段：BM25 召回分不直接等于票数
（词频有饱和上限），所以两套排法的装箱顺序显式按 `point_votes` 决定，召回分仅作同票兜底。

## 两套排法

- **热门优先 `popular_features_first`**：按点片票降序装箱，75 分钟、96 票的热门长片先占场。
- **保小片 `small_school_shorts_guarded`**：每个必看题材先锁定最短拷贝，再用剩余容量补片。
- 装箱器遵守 `block_minutes` 总时长与 `turnover_minutes` 换场（首片无换场，其后每片 +5 分钟），
  装不下的拷贝在 `skips` 中给出 `exceeds-block-minutes` 归因。
- 回执判定：必看题材全覆盖是硬门槛。两套都满足才按满足票数择优；只有一套满足就发那套；
  都不满足则 `manual-review`（待协调），不硬出片单。

## 六个场景（见 `report.json`）

1. `baseline-before-unsubscribe`（120 分钟）：热门排法被长片占满，缺 animation/archives/science
   三个必看题材、不可签发；保小片排法覆盖全部题材 → 推荐保小片排法。
2. `roomier-block-both-valid-votes-decide`（180 分钟）：两套都能覆盖全部必看题材，
   热门排法满足 214 票 > 保小片 124 票 → 推荐热门排法（"两套都兑现时热门长片满足更多点片意愿"）。
3. `late-unsubscribe-before-issuance`：签发前到达的退订把热门长片及其 96 票移出候选，
   两套排法都不再受其影响，仍可正常成单。
4. `mandatory-genre-lost-pending-coordination`：必看 science 题材唯一可排拷贝被退订，
   两套排法都补不上 → 联映回执 `manual-review`。
5. `withdrawal-event-beyond-boundary-quarantined`：事件时间晚于发布生效时刻的退订
   被 `verify_delta_timing` 隔离（quarantine 计数 1），拷贝保留在候选中。
6. `partial-authorization-excluded-from-joint-program`：只授权 school-north 的拷贝
   对联映台不可见、对持角色的单校台可见，证明剔除来自授权而非数据缺失，杜绝越权放映。
