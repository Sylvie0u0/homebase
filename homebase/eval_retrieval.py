"""Offline evaluation of memory recall — how well does Homebase find the right memories?

    python -m homebase.eval_retrieval                 # every embedder that's installed
    python -m homebase.eval_retrieval --embedder hashing

Uses the labelled set in evals/retrieval_set.json (a fictional student's memories + messages, each
message labelled with the memories that *should* come back). Runs in a throw-away database, so your
own data is never touched, and calls no model API (embeddings are computed locally), so it's free.

Metrics
  Ranking quality (ignores the threshold — "is the right memory near the top?"):
    hit@k        share of messages whose relevant memory is in the top k
    recall@k     share of all relevant memories that appear in the top k
    precision@k  share of the top k that is relevant
    MRR          mean of 1 / (rank of the first relevant memory)
  As deployed (top `recall_limit`, then only scores ≥ the embedder's threshold — what the model actually sees):
    precision    of everything recalled, how much was relevant
    recall       of everything relevant, how much was recalled
    false alarms share of "nothing relevant" messages that still recalled something
  Threshold sweep: precision / recall / F1 at other thresholds, to pick a better one.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

from . import config, db, embed, memory

SET_PATH = config.ROOT / "evals" / "retrieval_set.json"
OUT_DIR = config.ROOT / "evals" / "results"
KS = (1, 3, 6)


def load_set(path: Path = SET_PATH) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    ids = {m["id"] for m in data["memories"]}
    for q in data["queries"]:
        unknown = set(q["relevant"]) - ids
        if unknown:
            raise ValueError(f"{q['q']!r} lists unknown memories {unknown}")
    return data


def _available() -> dict:
    out = {"hashing": embed.HashingEmbedder}
    try:
        import fastembed  # noqa: F401
        model = os.getenv("EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
        out["fastembed"] = lambda: embed.FastEmbedEmbedder(model)
    except ImportError:
        pass
    return out


def _f1(p: float, r: float) -> float:
    return 2 * p * r / (p + r) if p + r else 0.0


def evaluate(embedder, data: dict, limit: int = 6) -> dict:
    """Score one embedder on the labelled set. Uses whatever database is open (call inside a temp db)."""
    embed.set_embedder(embedder)
    db.execute("DELETE FROM memories")
    by_db_id = {}
    for m in data["memories"]:
        by_db_id[memory.add(m["content"], kind="recall")["id"]] = m["id"]
    pool = memory.all_memories("recall")
    embed.vectors([m["content"] for m in pool])               # embed memories once, outside the timing

    runs, ms = [], []
    for q in data["queries"]:
        t0 = time.perf_counter()
        ranked = embed.rank(q["q"], pool)
        ms.append((time.perf_counter() - t0) * 1000)
        runs.append({"q": q["q"], "relevant": set(q["relevant"]),
                     "ranked": [(score, by_db_id[m["id"]]) for score, m in ranked]})

    labelled = [r for r in runs if r["relevant"]]
    empty = [r for r in runs if not r["relevant"]]

    def at_k(k):
        hits = [len(r["relevant"] & {i for _, i in r["ranked"][:k]}) for r in labelled]
        return {"hit": sum(h > 0 for h in hits) / len(labelled),
                "recall": sum(hits) / sum(len(r["relevant"]) for r in labelled),
                "precision": sum(hits) / (k * len(labelled))}

    def mrr():
        total = 0.0
        for r in labelled:
            rank = next((n for n, (_, i) in enumerate(r["ranked"], 1) if i in r["relevant"]), None)
            total += 1 / rank if rank else 0
        return total / len(labelled)

    def deployed(threshold):
        returned = hits = 0
        for r in labelled:
            got = {i for s, i in r["ranked"][:limit] if s >= threshold}
            returned += len(got)
            hits += len(got & r["relevant"])
        false_alarm = [any(s >= threshold for s, _ in r["ranked"][:limit]) for r in empty]
        returned += sum(sum(s >= threshold for s, _ in r["ranked"][:limit]) for r in empty)
        relevant = sum(len(r["relevant"]) for r in labelled)
        p = hits / returned if returned else 1.0
        rc = hits / relevant
        return {"threshold": round(threshold, 3), "precision": p, "recall": rc, "f1": _f1(p, rc),
                "false_alarm_rate": sum(false_alarm) / len(empty) if empty else 0.0,
                "avg_recalled": returned / len(runs)}

    # sweep: every distinct top-`limit` score is a candidate threshold
    scores = sorted({round(s, 3) for r in runs for s, _ in r["ranked"][:limit]})
    grid = sorted(set(scores[:: max(1, len(scores) // 60)]) | {round(embedder.threshold, 3)})
    sweep = [deployed(t) for t in grid]
    best = max(sweep, key=lambda x: (x["f1"], x["precision"]))

    # which messages miss their memory entirely in the top 3 (useful for error analysis)
    misses = [r["q"] for r in labelled if not (r["relevant"] & {i for _, i in r["ranked"][:3]})]
    return {
        "embedder": getattr(embedder, "name", type(embedder).__name__),
        "memories": len(pool), "messages": len(runs), "with_relevant": len(labelled), "nothing_relevant": len(empty),
        "ranking": {f"@{k}": at_k(k) for k in KS} | {"mrr": mrr()},
        "deployed": deployed(embedder.threshold) | {"limit": limit},
        "best_threshold": best,
        "sweep": sweep,
        "misses_top3": misses,
        "ms_per_query": {"median": statistics.median(ms), "p90": sorted(ms)[int(0.9 * (len(ms) - 1))]},
    }


def run(names: list[str] | None = None, limit: int = 6, path: Path = SET_PATH) -> list[dict]:
    data = load_set(path)
    available = _available()
    names = names or list(available)
    results = []
    for name in names:
        if name not in available:
            raise SystemExit(f"{name} is not installed (pip install -r requirements-embed.txt)")
    # A throw-away database: set the current one aside (init() would close it) and put it back afterwards.
    prev = (db._conn, db._path, embed._embedder, embed._status)
    with tempfile.TemporaryDirectory() as tmp:
        db._conn = None
        db.init(Path(tmp) / "eval.db")
        try:
            for name in names:
                results.append(evaluate(available[name](), data, limit))
        finally:
            db._conn.close()
            db._conn, db._path, embed._embedder, embed._status = prev
    return results


def report(results: list[dict]) -> str:
    pct = lambda x: f"{100 * x:.0f}%"                       # noqa: E731
    r0 = results[0]
    lines = ["# Memory recall evaluation", "",
             f"{r0['memories']} memories, {r0['messages']} messages ({r0['with_relevant']} with a relevant memory, "
             f"{r0['nothing_relevant']} with none). English, Chinese and cross-language pairs.", "",
             "## Ranking (is the right memory near the top?)", "",
             "| embedder | hit@1 | hit@3 | recall@3 | recall@6 | precision@3 | MRR |", "|---|---|---|---|---|---|---|"]
    for r in results:
        k = r["ranking"]
        lines.append(f"| {r['embedder']} | {pct(k['@1']['hit'])} | {pct(k['@3']['hit'])} | {pct(k['@3']['recall'])} | "
                     f"{pct(k['@6']['recall'])} | {pct(k['@3']['precision'])} | {k['mrr']:.2f} |")
    lines += ["", "## As deployed (top 6, above the threshold — what the model actually sees)", "",
              "| embedder | threshold | precision | recall | F1 | false alarms | avg recalled | best threshold (F1) |",
              "|---|---|---|---|---|---|---|---|"]
    for r in results:
        d, b = r["deployed"], r["best_threshold"]
        lines.append(f"| {r['embedder']} | {d['threshold']} | {pct(d['precision'])} | {pct(d['recall'])} | {d['f1']:.2f} | "
                     f"{pct(d['false_alarm_rate'])} | {d['avg_recalled']:.1f} | {b['threshold']} → P {pct(b['precision'])}, "
                     f"R {pct(b['recall'])}, F1 {b['f1']:.2f} |")
    lines += ["", "## Speed", ""]
    for r in results:
        lines.append(f"- {r['embedder']}: {r['ms_per_query']['median']:.1f} ms per message (median), "
                     f"{r['ms_per_query']['p90']:.1f} ms p90")
    for r in results:
        if r["misses_top3"]:
            lines += ["", f"## Misses for {r['embedder']} (relevant memory not in the top 3)", ""]
            lines += [f"- {q}" for q in r["misses_top3"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--embedder", action="append", help="hashing / fastembed (default: all installed)")
    ap.add_argument("--limit", type=int, default=6, help="memories recalled per message (recall_limit)")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()
    results = run(args.embedder, args.limit)
    text = report(results)
    print(text)
    if not args.no_save:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "retrieval.md").write_text(text, encoding="utf-8")
        slim = [{k: v for k, v in r.items() if k != "sweep"} | {"sweep": r["sweep"]} for r in results]
        (OUT_DIR / "retrieval.json").write_text(json.dumps(slim, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved to {OUT_DIR}/retrieval.md and retrieval.json")


if __name__ == "__main__":
    main()
