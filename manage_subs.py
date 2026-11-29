#!/usr/bin/env python3
import json
import sys
import time
from pathlib import Path

SUBSCRIBERS_FILE = Path("data/subscribers.json")

def load():
    if not SUBSCRIBERS_FILE.exists():
        return {}
    return json.loads(SUBSCRIBERS_FILE.read_text())

def save(d):
    tmp = SUBSCRIBERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2))
    tmp.replace(SUBSCRIBERS_FILE)

def list_subs():
    d = load()
    if not d:
        print("(пусто)")
        return
    print(f"{'chat_id':>15} | {'expires':<20} | status")
    print("-" * 55)
    now = time.time()
    for cid, rec in d.items():
        exp = rec.get("expiry_ts", 0)
        st = "ACTIVE" if exp > now else "EXPIRED"
        print(f"{cid:>15} | {time.strftime('%Y-%m-%d %H:%M', time.localtime(exp)):<20} | {st}")

def grant():
    cid = input("chat_id: ").strip()
    if not cid:
        return
    days_str = input("дней (по умолчанию 30): ").strip()
    days = int(days_str) if days_str.isdigit() else 30

    d = load()
    now = time.time()
    cur = d.get(cid, {}).get("expiry_ts", now)
    new_exp = max(cur, now) + days * 86400
    d[cid] = {"expiry_ts": new_exp, "paid_ts": now, "total_stars": 0, "purchase_count": 1}
    save(d)
    print(f"OK: {cid} продлён до {time.strftime('%Y-%m-%d %H:%M', time.localtime(new_exp))}")

def revoke():
    cid = input("chat_id: ").strip()
    if not cid:
        return
    d = load()
    if cid in d:
        del d[cid]
        save(d)
        print(f"OK: {cid} отозван")
    else:
        print(f"NOT FOUND: {cid}")

def main():
    while True:
        print("\n=== УПРАВЛЕНИЕ ПОДПИСКАМИ ===")
        list_subs()
        print("\n  a) выдать / продлить")
        print("  r) отозвать")
        print("  0) назад")
        choice = input("> ").strip().lower()
        if choice == "0":
            break
        elif choice == "a":
            grant()
        elif choice == "r":
            revoke()
        else:
            print("Неверный ввод.")

if __name__ == "__main__":
    main()
