"""Send a daily trade-alert email after the pipeline runs.

    python -m congress.notify

Reads the latest picks from web/public/picks/recs.json and the agent desk
export (if present), formats a concise email, and sends it via Gmail SMTP.
Requires GMAIL_APP_PASSWORD and optionally NOTIFY_EMAIL in the environment.
"""
from __future__ import annotations

import json
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from .config import ROOT

PICKS_PATH = ROOT / "web" / "public" / "picks" / "recs.json"
AGENTS_PATH = PICKS_PATH.with_name("agents.json")
OPTIONS_PATH = PICKS_PATH.with_name("options.json")
SENDER = "jorgemolina900@gmail.com"
DEFAULT_TO = SENDER


def _load_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _picks_section(recs: dict) -> str:
    rows = recs.get("rows", [])
    buys = [r for r in rows if r["rec"] == "buy"]
    watches = [r for r in rows if r["rec"] == "watch"]
    counts = recs.get("counts", {})

    lines = [f"Picks as of {recs.get('asof', '?')}", ""]

    if buys:
        lines.append(f"🟢 BUY ({len(buys)}):")
        for r in buys:
            size = f" — ${r['suggested_usd']:.0f}" if r.get("suggested_usd") else ""
            lines.append(f"  • {r['ticker']} ({r.get('member', '?')}) — {r.get('amount_raw', '?')}{size}")
        lines.append("")

    if watches:
        lines.append(f"👀 WATCH ({len(watches)}):")
        for r in watches[:15]:
            lines.append(f"  • {r['ticker']} ({r.get('member', '?')}) — {r.get('amount_raw', '?')}")
        if len(watches) > 15:
            lines.append(f"  ... and {len(watches) - 15} more")
        lines.append("")

    sell = counts.get("sell_if_owned", 0)
    dont = counts.get("dont_buy", 0)
    lines.append(f"Also: {sell} sell-if-owned, {dont} don't-buy, {counts.get('not_rated', 0)} not rated")
    return "\n".join(lines)


def _agents_section(data: dict) -> str:
    if not data:
        return ""
    lines = ["", "── Agent Desk ──"]
    accs = data.get("accounts", {})
    for key, label in [("agents", "Agents"), ("stats", "Statistical"), ("spy", "SPY")]:
        a = accs.get(key, {})
        if a.get("value"):
            ret = a.get("return", 0)
            sign = "+" if ret >= 0 else ""
            lines.append(f"  {label}: ${a['value']:.0f} ({sign}{ret*100:.1f}%)")

    decisions = data.get("decisions", [])
    recent = [d for d in decisions if d.get("age_days", 999) < 2]
    if recent:
        congress = [d for d in recent if d.get("source", "congress") == "congress"]
        wl = [d for d in recent if d.get("source") == "watchlist"]
        if congress:
            lines.append("")
            lines.append("Congress signals analyzed:")
            for d in congress:
                lines.append(f"  • {d['ticker']} → {d.get('rating', '?')} ({d.get('member', '?')})")
        if wl:
            lines.append("")
            lines.append("Watchlist analyzed:")
            for d in wl:
                lines.append(f"  • {d['ticker']} → {d.get('rating', '?')}")

    budget = data.get("budget", {})
    if budget:
        lines.append(f"\nBudget: ${budget.get('spent', 0):.2f} / ${budget.get('cap', 0):.0f} ({budget.get('period', 'this month')})")
    return "\n".join(lines)


def _options_section(data: dict | None) -> str:
    if not data:
        return ""
    lines = ["", "", "── Options Desk ──"]
    r, cleared = data["record"], [t for t in data["ideas"] if t["label"] == "trade"]
    if data["ideas"] and not cleared:
        lines.append("  No idea is cleared for real money: paper only.")
    for t in (cleared or data["ideas"])[:6]:
        tag = "TRADE" if t["label"] == "trade" else "paper"
        lines.append(f"  • [{tag}] {t['ticker']}: {t['title']} — ${t['max_loss_usd']:,.0f} at risk per contract, exit by {t['exit_due']}")
    if not data["ideas"]:
        lines.append("  No new ideas.")
    closed = f", {r['n']} closed at {r['mean_pnl']:+.1%} on average" if r["n"] else ""
    lines.append(f"  Paper trades: {len(data['open'])} open{closed}")
    return "\n".join(lines)


def build_email(recs: dict, agents_data: dict | None, options_data: dict | None = None) -> tuple[str, str]:
    buys = [r for r in recs.get("rows", []) if r["rec"] == "buy"]
    watches = [r for r in recs.get("rows", []) if r["rec"] == "watch"]

    if buys:
        subject = f"🟢 {len(buys)} Buy signal{'s' if len(buys) != 1 else ''}: {', '.join(r['ticker'] for r in buys[:5])}"
    elif watches:
        subject = f"👀 {len(watches)} Watch signal{'s' if len(watches) != 1 else ''} — no Buys today"
    else:
        subject = "📊 Congress Trades — no actionable signals today"

    body = _picks_section(recs)
    if agents_data:
        body += _agents_section(agents_data)
    body += _options_section(options_data)
    body += f"\n\n—\nGenerated {recs.get('generated', '?')}"
    return subject, body


def send(subject: str, body: str, to: str | None = None) -> None:
    password = os.environ.get("GMAIL_APP_PASSWORD", "")
    if not password:
        print("GMAIL_APP_PASSWORD not set; skipping email notification")
        return

    to = to or os.environ.get("NOTIFY_EMAIL", DEFAULT_TO)
    msg = MIMEMultipart("alternative")
    msg["From"] = SENDER
    msg["To"] = to
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(SENDER, password)
        s.sendmail(SENDER, [to], msg.as_string())
    print(f"Email sent to {to}: {subject}")


def main() -> None:
    recs = _load_json(PICKS_PATH)
    if not recs:
        print("No picks data found; skipping notification")
        return
    agents_data = _load_json(AGENTS_PATH)
    subject, body = build_email(recs, agents_data, _load_json(OPTIONS_PATH))
    print(f"--- Email preview ---\nSubject: {subject}\n\n{body}\n---")
    send(subject, body)


if __name__ == "__main__":
    main()
