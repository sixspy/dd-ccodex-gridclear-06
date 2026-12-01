# 电力现货出清台（22-gridclear）

- **所属领域**：其它垂类行业  
- **子方向**：电力现货市场出清与结算  
- **端口**：`12540:8000`（`docker compose up -d --build`）

## 骨架一句话

交易日申报截止后须先封存边际出清快照，才能回写正式结算电量；未封存出清快照则正式结算电量零增；阻塞管理锁定后才能入账偏差考核。

## H3 备择写路径

| 链路 | 路径甲 | 路径乙 |
| --- | --- | --- |
| 出清快照→结算 | 未封存整笔拒写正式结算 | 影子结算草案待封存后原子升正 |
| 阻塞锁→偏差考核 | 缺阻塞锁整笔拒写考核 | 影子考核草案 |
| 闸门→出清演算 | 未关闸禁跑正式出清 | 试算出清不落正式封存链 |

### gc-06 定稿：未锁阻塞段影子考核不得升正（甲写法）

`POST /api/imbalance/promote` 采用甲写法：阻塞锁核验与草案→正式行改写
绑在同一 SQLite `BEGIN IMMEDIATE` 事务内，未锁则事务失败、正式考核行零增。
两路并发升正抢「考核升正互斥」`row_locks` 键，仅一路原子并入正式考核栏，
另一路只落「考核升正争用」痕，正式考核栏不落。不得与乙写法（独立影子
考核匣）混用。

偏差考核投影口径：`assessment_kind='formal'` → `is_formal=true`（绿）；
`draft` 且未锁 → `promotion_state=shadow / 影子草案`；`draft` 且已锁 →
`pending_promotion / 待升正`。正式考核区绿态只认服务端 `is_formal`，
禁止页面本地推断。

```bash
pytest tests/gc_f06_draft_promote.py tests/gc_f06_mirage_draft.py \
       tests/gc_f06_race_draft.py tests/gc_f06_pages_smoke.py
python scripts/race_gc_f06_draft_up.py   # 双路争用 + P6 120 路压迫
```

## 账号

| 用户名 | 密码 | 角色 |
| --- | --- | --- |
| dispatcher | grid123 | 出清调度 |
| trader | bid123 | 申报员 |
| viewer | view123 | 只读 |

## 一键起栈

```bash
cd projects/22-gridclear
docker compose up -d --build
# 浏览器 http://127.0.0.1:12516
```

## 本地开发

```bash
cd projects/22-gridclear
pip install -r requirements.txt
python -m uvicorn app:app --app-dir backend --reload --port 8000
pytest
python scripts/count_loc.py
```

## 业务模块（后端）

`clearing_engine` · `gates_svc` · `clearing_svc` · `snapshots_svc` · `settlements_svc` · `congestion_svc` · `imbalance_svc` · `market_svc` · `audit_svc` · `locks_svc` · `stubs_scada` · `stubs_cim`

## 前端视图

出清看板 · 申报曲线 · 结算流水 · 阻塞锁 · 偏差考核 · 交易日历 · 机组 · 主体 · 空桩桥 · 操作审计