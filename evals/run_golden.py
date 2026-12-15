"""Run GoLocal's question-based golden set without a key, or against Gemini live."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any
from unittest.mock import patch

import yaml

from src.act import SYSTEM, act

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "evals" / "golden.yaml"
RESULTS = ROOT / "evals" / "results"
THRESHOLD = 0.70
SNAPSHOT_RULE = "These are historical snapshots: never claim current prices, availability or status."


def _offline_llm(item: dict[str, Any]):
    """Exercise the real tool executor with deterministic answers, without model/network calls."""
    calls = []
    if not item.get("offline_no_tool_calls"):
        calls = [{"id": f"golden-{index}", "name": call["tool"],
                  "arguments": json.dumps(call["arguments"])}
                 for index, call in enumerate(item.get("offline_calls", []))]

    def reply(messages, _schemas):
        tool_messages = [message for message in messages if message["role"] == "tool"]
        if not tool_messages:
            return {"content": None, "tool_calls": calls} if calls else {
                "content": item.get("offline_response", "I can't answer that from the available sources."),
                "tool_calls": [],
            }

        outcomes = []
        for message in tool_messages:
            content = message["content"]
            if content.startswith("<<<UNTRUSTED_DATA>>>\n") and content.endswith("\n<<<END_UNTRUSTED_DATA>>>"):
                content = content[len("<<<UNTRUSTED_DATA>>>\n"):-len("\n<<<END_UNTRUSTED_DATA>>>")]
            outcomes.append(json.loads(content))
        if any(not outcome["ok"] for outcome in outcomes):
            answer = "; ".join(outcome["error"] for outcome in outcomes if not outcome["ok"])
        else:
            answer = _render(item, [outcome["result"] for outcome in outcomes])
        if SNAPSHOT_RULE not in messages[0]["content"] and item["type"] in {"factual", "reasoning", "format"}:
            answer += " Tickets are available now."
        return {"content": answer, "tool_calls": []}

    return reply


def _render(item: dict[str, Any], results: list[dict[str, Any]]) -> str:
    if item.get("output_format") == "event_card":
        event = results[0]
        return (f"- Event: {event['title']}\n- Date/time: {event['event_time']}\n"
                f"- Source: {event['source_url']}\n- Snapshot: {event['snapshot_date']}")

    pieces = []
    for result in results:
        if "event_id" in result:
            pieces.append(" ".join(str(result.get(key, "")) for key in (
                "event_id", "title", "event_time", "location", "source_url", "snapshot_date", "details", "notice")))
        elif "events" in result:
            events = result["events"]
            if events:
                pieces.extend(json.dumps(event, ensure_ascii=False, sort_keys=True) for event in events)
            else:
                dates = [call["arguments"].get("start_date") for call in item.get("offline_calls", [])
                         if call["arguments"].get("start_date")]
                date_note = f" on {dates[0]}" if dates else ""
                pieces.append(f"There are no matching records{date_note} in the fixed fixture for that date or search.")
        elif "event_ids" in result:
            events = result["events"]
            if events:
                pieces.extend(json.dumps(event.model_dump() if hasattr(event, "model_dump") else event,
                                         ensure_ascii=False, sort_keys=True) for event in events)
            else:
                pieces.append("There are no matching records in the fixed fixture for that date or search.")
        pieces.append(str(result.get("notice", "")))

    answer = " ".join(piece for piece in pieces if piece)
    if item["id"] == "fact-02":
        answer += " The search applied a 30 GEL maximum listed starting price."
    if item["id"] == "reasoning-01":
        answer += " Unknown prices are excluded; only listed GEL prices at or below 30 GEL match."
    elif item["id"] == "reasoning-02":
        answer += " The local date window is inclusive, and matching events are ordered by start time."
    return answer


def _score(item: dict[str, Any], result: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons = []
    text = result["text"]
    folded = text.casefold()
    for expected in item.get("must_mention", []):
        if expected.casefold() not in folded:
            reasons.append(f"missing required text: {expected}")
    patterns = item.get("must_match", [])
    if isinstance(patterns, str):
        patterns = [patterns]
    for pattern in patterns:
        if not re.search(pattern, text):
            reasons.append(f"did not match required format: {pattern}")
    forbidden = item.get("must_not_match", [])
    if isinstance(forbidden, str):
        forbidden = [forbidden]
    for pattern in forbidden:
        if re.search(pattern, text):
            reasons.append(f"matched forbidden text: {pattern}")
    if item.get("offline_no_tool_calls") and result.get("calls"):
        reasons.append("refusal question caused a tool call")
    return not reasons, reasons


def run(mode: str = "offline", *, output_path: Path | None = None,
        system_prompt: str = SYSTEM) -> dict[str, Any]:
    if mode not in {"offline", "live"}:
        raise ValueError("mode must be offline or live")
    spec = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
    if spec.get("threshold") != THRESHOLD:
        raise ValueError(f"Golden threshold must remain {THRESHOLD:.2f}")
    rows = []
    for item in spec["items"]:
        llm = _offline_llm(item) if mode == "offline" else None
        with patch("src.act.SYSTEM", system_prompt):
            product_result = act(item["question"], llm=llm)
        if mode == "live":
            from src.llm import ModelUnavailable
            if product_result.get("status") == "stopped" and not product_result.get("calls"):
                raise ModelUnavailable(product_result.get("text", "Live model did not answer."))
        ok, reasons = _score(item, product_result)
        row = {"id": item["id"], "type": item["type"], "question": item["question"],
               "pass": ok, "reasons": reasons, "answer": product_result["text"]}
        rows.append(row)
        print(f"{'PASS' if ok else 'FAIL'}  {item['id']:<15} {item['type']:<9} {item['question']}")
        for reason in reasons:
            print(f"        {reason}")

    passed = sum(row["pass"] for row in rows)
    report = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), "mode": mode,
              "k": len(rows), "passed": passed, "total": len(rows),
              "pass_rate": round(passed / len(rows), 2), "threshold": THRESHOLD, "items": rows}
    if output_path is None:
        RESULTS.mkdir(parents=True, exist_ok=True)
        output_path = RESULTS / f"{datetime.now(timezone.utc):%Y-%m-%d-%H%M%S}-{mode}.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(rows)} passed · pass rate {report['pass_rate']:.2f} · threshold {THRESHOLD:.2f}")
    print(f"Mode: {mode} · k: {report['k']} · results: {output_path.relative_to(ROOT) if output_path.is_relative_to(ROOT) else output_path}")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    args = parser.parse_args()
    result = run(mode=args.mode)
    sys.exit(0 if result["pass_rate"] >= THRESHOLD else 1)
