"""Compare a request with the limits. Prints JSON; no network, no files."""
import argparse
import json

LIMITS = {   # most items and least notice in working days, as in references/limits.md
    "standard": (10, 3),
    "priority": (5, 1),
    "bulk": (100, 10),
}

parser = argparse.ArgumentParser()
parser.add_argument("--type", required=True, choices=sorted(LIMITS))
parser.add_argument("--items", required=True, type=int)
parser.add_argument("--notice", required=True, type=int)
args = parser.parse_args()

max_items, min_notice = LIMITS[args.type]
problems = []
if args.items < 1:
    problems.append("a request needs at least 1 item")
if args.items > max_items:
    problems.append(f"{args.items} items is over the limit of {max_items} for a {args.type} request")
if args.notice < min_notice:
    problems.append(f"{args.notice} working days is less than the {min_notice} needed for a {args.type} request")
print(json.dumps({"type": args.type, "allowed": not problems, "max_items": max_items, "min_notice_days": min_notice,
                  "problems": problems}))
