"""A process item judged unmet at lines the run itself wrote outside any
subtask's merge — the final conformer's or an acceptance repair's commit —
reaches a re-drive worker (#772; DESIGN §8 *Delivery re-drive* rule 2).

Before the fix `_redrive_location_owners` gave such a line no owner, so the
item was recorded `no_code_target` ("names no code a subtask changed",
false) and the run could never converge. The run-path test drives the real
`_run_delivery_redrive` on a real git repository (the `World` of
`tests/test_delivery_redrive.py`): routing, the real blame, the group's real
commit. Stubbed: `claude_p` and the item judge. Synthetic text.
"""
from __future__ import annotations

from tests.test_delivery_redrive import World, _git, _prompt_entries

ITEMS = [{"item": "conformed line is clean", "span": "S1",
          "verifiability": "tree"},
         {"item": "new conformed file is clean", "span": "S2",
          "verifiability": "tree"},
         {"item": "pre-run line is clean", "span": "S3",
          "verifiability": "tree"}]


def _world(leerie, tmp_path, monkeypatch) -> World:
    """s1 integrates src/a.ts, s2 src/b.ts; then a conformer commit on the
    run branch appends line 3 of src/a.ts and writes src/z.ts, which no
    subtask touched. Item 0 cites the conformer's line of src/a.ts, item 1
    its line of src/z.ts, item 2 the pre-run line 1 of src/a.ts."""
    loc = lambda p, n: [{"path": p, "start_line": n, "end_line": n}]
    unmet = [{"item_index": 0, "item": ITEMS[0]["item"], "evidence": "bad a",
              "by": ["judge"], "locations": loc("src/a.ts", 3)},
             {"item_index": 1, "item": ITEMS[1]["item"], "evidence": "bad z",
              "by": ["judge"], "locations": loc("src/z.ts", 1)},
             {"item_index": 2, "item": ITEMS[2]["item"], "evidence": "bad 1",
              "by": ["judge"], "locations": loc("src/a.ts", 1)}]
    claims = [{"item_index": i, "kind": "process"} for i in range(3)]
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS, unmet=unmet,
              claims={"s1": claims, "s2": claims})
    (w.staging / "src/a.ts").write_text(
        (w.staging / "src/a.ts").read_text() + "// conformed\n")
    (w.staging / "src/z.ts").write_text("export const z = 0;\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "conformer: bound the page reads")
    head = _git(w.staging, "rev-parse", "HEAD")
    w.start = head
    w.st.data["delivery_gate"].update(
        final_sha=head,
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"),
        items=[{"item_index": i, "item": it["item"], "verdict": "unmet",
                "by": ["judge"]} for i, it in enumerate(ITEMS)])
    w.st.save()
    w.install(monkeypatch)

    async def fake_judge(task, its, staging, st, caps, models, efforts,
                         phase_label, **kw):
        return [], 1, None
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))
    return w


def test_conformer_written_lines_reach_a_redrive_worker(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.run()
    rec = w.st.data["delivery_redrive"]
    drives = [c for c in w.calls if c["sid"].startswith("delivery-redrive-")]
    prompts = {c["prompt"].split("`")[1]: c["prompt"] for c in drives}
    # The conformer's line of src/a.ts goes to s1, whose diff touches the
    # file; its line of src/z.ts, a file no subtask touched, to every
    # routed subtask: s1's group answers that reading, so it is closed for
    # s2's, which was routed it alone (DESIGN §8 rule 3 *A turn is
    # taken once*). The pre-run line goes to no one.
    g0, g1 = rec["rounds"][0]["groups"]
    assert (g0["members"], g1["members"]) == (["s1"], ["s2"])
    assert sorted(prompts) == ["s1"] and g1["closed"] == ["item-1"]
    assert ITEMS[0]["item"] in prompts["s1"]
    assert ITEMS[1]["item"] in prompts["s1"]
    assert ITEMS[2]["item"] not in prompts["s1"]
    assert sorted(rec["items_driven"]) == [0, 1]
    assert rec["unrouted_items"] == [
        {"item_index": 2, "item": ITEMS[2]["item"],
         "reason": "no_code_target"}]
    # The located notes carry the conformer's lines to their owners.
    shown = {sid: {e["item"]: e.get("locations")
                   for e in _prompt_entries(p) if e["kind"] == "unmet_item"}
             for sid, p in prompts.items()}
    z1 = [{"path": "src/z.ts", "start_line": 1, "end_line": 1}]
    assert shown == {
        "s1": {ITEMS[0]["item"]: [{"path": "src/a.ts", "start_line": 3,
                                   "end_line": 3}],
               ITEMS[1]["item"]: z1}}
    # Only the pre-run line is stated as no code the run wrote.
    w.L._decide_outcome(w.st, any_commits=True)
    reasons = [r for r in w.st.data["outcome_reasons"]
               if "is a constraint over the whole change" in r]
    assert reasons == [
        "item 2 is a constraint over the whole change whose unmet evidence "
        "names no code this run wrote that a re-drive worker may change, so "
        "no re-drive worker could be handed it"]
