"""联映片单编排：在 reelslot 引擎（M1-M6）之上执行两套排法与退化校验。

业务约束（对应任务描述）：
1. 只检索当前到场学校共同授权可见的拷贝：record.roles 非空即部分授权拷贝，
   联映台不持单校角色，引擎 print_licenses.resolve 的 is_visible 阶段即剔除。
2. 两套排法都受场次总时长 block_minutes 与换场 turnover_minutes 约束（半开贪心装箱）。
3. 任一到场学校约定的必看题材没排上 -> 联映回执 manual-review（待协调），不得硬出片单。
4. 签发前收到的迟到退订（withdraw 变更，事件时间 <= 发布生效时间）入库后，
   该拷贝及其点片票数不再进入候选，也不再影响成单。
5. 两套排法都兑现必看约定时，按有效点片票满足量择优（热门长片服务更多点片意愿）；
   只有一套兑现时只发那套；都不兑现时回执待协调。

引擎分工：BM25 召回负责把合规拷贝带入候选池（含 device/窗口/授权过滤与来源版本裁剪）；
点片票数 point_votes 是学生点片意愿的留痕字段，两套排法据此决定装箱顺序。
"""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from reelslot.domain import Projectionist  # noqa: E402
from reelslot.engine import ProjectionDesk  # noqa: E402
from reelslot.screening_terms.service import prepare  # noqa: E402
from reelslot.print_licenses.service import resolve  # noqa: E402
from reelslot.projection_windows.service import filter_records  # noqa: E402
from reelslot.genre_postings.service import retrieve  # noqa: E402

FIXTURE_PATH = Path(__file__).with_name("fixture.json")

# 到场学校与各自约定的必看题材（与拷贝 meta.genre_tags 对齐）
ATTENDING_SCHOOLS = {
    "school-north": ["documentary", "drama"],
    "school-south": ["documentary", "animation"],
    "school-east": ["science"],
    "school-west": ["science", "archives"],
}
REQUIRED_GENRES = sorted({g for genres in ATTENDING_SCHOOLS.values() for g in genres})


def load_fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def joint_actor(fixture):
    # 联映台不持有任何单校角色：带 roles 的拷贝（部分授权）在 resolve 阶段即不可见
    return Projectionist(fixture["actor"], frozenset(fixture["roles"]), True)


def eligible_pipeline(desk, fixture, actor):
    """走完 M1-M4 与召回，返回当前发布下联映台可见且合规的候选及过滤归因。"""
    now = fixture["clock"]
    frame, _ = desk.store.frame(now)
    query = prepare(fixture["request"], actor, frame, now)
    source = resolve(frame, query)
    admitted, denials = filter_records(query, source, frame)
    offers = retrieve(query, source, admitted, frame)
    pool = []
    for offer in offers:
        rec = offer.record
        pool.append({
            "id": rec.key,
            "label": rec.label,
            "group": rec.group,
            "genres": list(rec.license_data.get("genre_tags", [])),
            "runtime": int(rec.license_data.get("runtime_minutes", 0)),
            "votes": int(rec.license_data.get("point_votes", 0)),
            "recall_score": round(offer.score, 6),
            "reel": rec.license_data.get("reel", ""),
            "permit": rec.license_data.get("license_ref", ""),
        })
    return pool, denials, frame, query


def pack(pool, block_minutes, turnover_minutes, order_key):
    """按给定顺序贪心装箱：首片无换场，其后每片加 turnover；超出总时长即跳过。"""
    program, used, skipped = [], 0, []
    for item in sorted(pool, key=order_key):
        start = used + (turnover_minutes if program else 0)
        stop = start + item["runtime"]
        if stop > block_minutes:
            skipped.append({"id": item["id"], "reason": "exceeds-block-minutes",
                            "would_end_minute": stop})
            continue
        entry = dict(item)
        entry.update(start_minute=start, end_minute=stop)
        program.append(entry)
        used = stop
    return program, used, skipped


def evaluate(program, used, block_minutes, required):
    covered = sorted({g for item in program for g in item["genres"]})
    missing = sorted(set(required) - set(covered))
    return {
        "titles": [item["id"] for item in program],
        "schedule": [{"id": item["id"], "start_minute": item["start_minute"],
                      "end_minute": item["end_minute"]} for item in program],
        "running_minutes": used,
        "spare_minutes": block_minutes - used,
        "genres_covered": covered,
        "missing_required_genres": missing,
        "satisfied_point_votes": sum(item["votes"] for item in program),
        "all_commitments_met": not missing,
    }


def run_arrangements(desk, fixture, actor):
    pool, denials, frame, query = eligible_pipeline(desk, fixture, actor)
    block = fixture["request"]["context"]["block_minutes"]
    turnover = fixture["request"]["context"]["turnover_minutes"]

    # 排法 A 热门优先：点片票数降序（同票以引擎召回分、id 兜底），高票长片先占场
    popular, used_a, skipped_a = pack(
        pool, block, turnover,
        order_key=lambda c: (-c["votes"], -c["recall_score"], c["id"]))

    # 排法 B 保小片：每个必看题材先锁定最短拷贝，再用剩余容量接纳其余高票片
    anchors = []
    for genre in REQUIRED_GENRES:
        choices = [c for c in pool if genre in c["genres"] and c not in anchors]
        if choices:
            anchors.append(min(choices, key=lambda c: (c["runtime"], c["id"])))
    anchor_ids = {c["id"] for c in anchors}
    guarded, used_b, skipped_b = pack(
        pool, block, turnover,
        order_key=lambda c: (0 if c["id"] in anchor_ids else 1, c["runtime"], c["id"]))

    arrangements = {
        "popular_features_first": evaluate(popular, used_a, block, REQUIRED_GENRES),
        "small_school_shorts_guarded": evaluate(guarded, used_b, block, REQUIRED_GENRES),
    }
    diagnostics = {
        "eligible_pool": [p["id"] for p in pool],
        "gate_exclusions": denials,
        "skips": {"popular_features_first": skipped_a,
                  "small_school_shorts_guarded": skipped_b},
    }
    return arrangements, diagnostics


def decide_receipt(arrangements):
    """必看题材全覆盖是硬门槛；两排法都满足才看点片票，都不满足只能待协调。"""
    valid = {name: a for name, a in arrangements.items() if a["all_commitments_met"]}
    if not valid:
        return {
            "status": "manual-review",
            "reason": "required-genre-uncovered",
            "recommended_arrangement": None,
        }
    winner = max(valid, key=lambda name: (
        valid[name]["satisfied_point_votes"],
        -len(valid[name]["titles"]), name))
    return {
        "status": "schedule-mobile-screening",
        "reason": "",
        "recommended_arrangement": winner,
        "recommended_program": valid[winner],
    }


def withdrawal_packet(event, expected_cursor):
    return {
        "expected_cursor": expected_cursor,
        "effective": event["effective"],
        "patch": {"changes": [
            {"id": event["withdraw_id"], "at": event["recorded_at"], "action": "withdraw"}
        ]},
    }


def scenario_baseline(fixture, actor):
    with TemporaryDirectory() as scratch:
        desk = ProjectionDesk(Path(scratch) / "baseline.sqlite", lambda: fixture["clock"])
        desk.seed(fixture)
        arrangements, diag = run_arrangements(desk, fixture, actor)
        decision = decide_receipt(arrangements)
        native = desk.decide(fixture["request"], actor)
        return {"scenario": "baseline-before-unsubscribe", **diag,
                "arrangements": arrangements, "joint_decision": decision,
                "native_engine_receipt": {"status": native["status"],
                                           "items": [i["id"] for i in native["items"]]}}


def scenario_late_unsubscribe(fixture, actor):
    with TemporaryDirectory() as scratch:
        desk = ProjectionDesk(Path(scratch) / "late.sqlite", lambda: fixture["clock"])
        desk.seed(fixture)
        event = fixture["late_unsubscribe"]
        publication = desk.publish(withdrawal_packet(event, 1))
        arrangements, diag = run_arrangements(desk, fixture, actor)
        decision = decide_receipt(arrangements)
        native = desk.decide(fixture["request"], actor)
        return {"scenario": "late-unsubscribe-before-issuance", "event": event,
                "published_cursor": publication["cursor"],
                "withdrawn_print_still_in_pool": event["withdraw_id"] in diag["eligible_pool"],
                **diag, "arrangements": arrangements, "joint_decision": decision,
                "native_engine_receipt": {"status": native["status"],
                                           "items": [i["id"] for i in native["items"]]}}


def scenario_mandatory_gap(fixture, actor):
    with TemporaryDirectory() as scratch:
        desk = ProjectionDesk(Path(scratch) / "gap.sqlite", lambda: fixture["clock"])
        desk.seed(fixture)
        event = fixture["mandatory_loss"]
        publication = desk.publish(withdrawal_packet(event, 1))
        arrangements, diag = run_arrangements(desk, fixture, actor)
        decision = decide_receipt(arrangements)
        native = desk.decide(fixture["request"], actor)
        return {"scenario": "mandatory-genre-lost-pending-coordination", "event": event,
                "published_cursor": publication["cursor"], **diag,
                "arrangements": arrangements, "joint_decision": decision,
                "native_engine_receipt": {"status": native["status"],
                                           "items": [i["id"] for i in native["items"]]}}


def scenario_roomier_block(fixture, actor):
    """加长场次（180 分钟）：两套排法都能覆盖全部必看题材，此时按点片票择优。

    热门长片与全部短片都能装下，热门排法因纳入 96 票长片而满足更多点片意愿。
    """
    roomy = json.loads(json.dumps(fixture))
    roomy["request"]["context"]["block_minutes"] = 180
    with TemporaryDirectory() as scratch:
        desk = ProjectionDesk(Path(scratch) / "roomy.sqlite", lambda: roomy["clock"])
        desk.seed(roomy)
        arrangements, diag = run_arrangements(desk, roomy, actor)
        decision = decide_receipt(arrangements)
        return {"scenario": "roomier-block-both-valid-votes-decide",
                "block_minutes": 180, **diag,
                "arrangements": arrangements, "joint_decision": decision}


def scenario_event_boundary(fixture, actor):
    """退订事件时间晚于发布生效时刻：被 verify_delta_timing 隔离，拷贝仍在候选中。"""
    event = dict(fixture["late_unsubscribe"])
    event["recorded_at"] = event["effective"] + 30  # 越过发布边界
    packet = withdrawal_packet(event, 1)
    with TemporaryDirectory() as scratch:
        desk = ProjectionDesk(Path(scratch) / "boundary.sqlite", lambda: fixture["clock"])
        desk.seed(fixture)
        publication = desk.publish(packet)
        arrangements, diag = run_arrangements(desk, fixture, actor)
        frame, _ = desk.store.frame(fixture["clock"])
        return {
            "scenario": "withdrawal-event-beyond-boundary-quarantined",
            "event": event,
            "published_cursor": publication["cursor"],
            "quarantine": publication["quarantined"],
            "print_retained": event["withdraw_id"] in diag["eligible_pool"],
            "release_issues": frame.data.get("issues", []),
            "eligible_pool": diag["eligible_pool"],
        }


def scenario_partial_authorization(fixture):
    actor_joint = joint_actor(fixture)
    actor_school = Projectionist("school-north-desk", frozenset(["school-north"]), True)
    target = "reel-drama-feature-partial"
    with TemporaryDirectory() as scratch:
        desk = ProjectionDesk(Path(scratch) / "auth.sqlite", lambda: fixture["clock"])
        desk.seed(fixture)
        joint_pool, _, _, _ = eligible_pipeline(desk, fixture, actor_joint)
        school_pool, _, _, _ = eligible_pipeline(desk, fixture, actor_school)
    return {
        "scenario": "partial-authorization-excluded-from-joint-program",
        "restricted_print": target,
        "visible_to_joint_desk": target in [p["id"] for p in joint_pool],
        "visible_to_authorized_school_desk": target in [p["id"] for p in school_pool],
        "joint_desk_eligible_pool": [p["id"] for p in joint_pool],
    }


def main_results(fixture, actor):
    return [
        scenario_baseline(fixture, actor),
        scenario_roomier_block(fixture, actor),
        scenario_late_unsubscribe(fixture, actor),
        scenario_mandatory_gap(fixture, actor),
        scenario_event_boundary(fixture, actor),
        scenario_partial_authorization(fixture),
    ]


def main():
    fixture = load_fixture()
    actor = joint_actor(fixture)
    report = {
        "attending_schools": ATTENDING_SCHOOLS,
        "required_genres": REQUIRED_GENRES,
        "block_minutes": fixture["request"]["context"]["block_minutes"],
        "turnover_minutes": fixture["request"]["context"]["turnover_minutes"],
        "results": main_results(fixture, actor),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
