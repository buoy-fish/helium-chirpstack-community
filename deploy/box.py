#!/usr/bin/env python3
"""The decisions deploy/*.sh make on the console box, kept here so they're tested.

Python 3.8+, stdlib only (the box has no pip). The shell scripts do the I/O;
this file only reads text and answers.
"""
import re
import sys


class Refused(Exception):
    """The box isn't in the state the deploy expects; change nothing."""


def _image_line(lines, service):
    """Index of `service`'s image line in a compose file, by indentation.

    Line-based, not a YAML parser (no PyYAML on the box). It handles the box's
    file: services at 2 spaces, their keys at 4. Anything else refuses.
    """
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == f"  {service}:":
            start = i
            break
    if start is None:
        raise Refused(f"no service {service!r} in the compose file")
    for line_no in range(start + 1, len(lines)):
        line = lines[line_no]
        if re.match(r"^  \S", line) or re.match(r"^\S", line):
            break  # next service, or a top-level key
        if re.match(r"^    image:\s*\S", line):
            return line_no
    raise Refused(f"service {service!r} has no image line")


def current_image(text, service):
    lines = text.splitlines(keepends=True)
    return lines[_image_line(lines, service)].split("image:", 1)[1].strip()


def swap_image(text, service, new_image):
    """Return `text` with only `service`'s image line set to `new_image`."""
    if "@sha256:" not in new_image:
        raise Refused(f"{new_image!r} isn't pinned by digest")
    lines = text.splitlines(keepends=True)
    i = _image_line(lines, service)
    old = lines[i].split("image:", 1)[1].strip()
    if old == new_image:
        raise Refused(f"{service} already runs {new_image}")
    end = "\n" if lines[i].endswith("\n") else ""
    lines[i] = f"    image: {new_image}{end}"
    return "".join(lines)


def _counts(text):
    return dict(line.split("|", 1) for line in text.splitlines() if "|" in line)


# A purge deletes a user, their tenant and its applications (cascading to
# devices and gateways), so any drop there fails; so does an API key. Users do
# delete a device or a gateway now and then, so other tables may lose up to
# SMALL_DROP rows in the window. A false rollback costs a minute, no data.
STRICT_TABLES = {"tenant", "application", "user", "api_key"}
SMALL_DROP = 5


def counts_dropped(before, after):
    """Tables whose row count fell more than users plausibly delete in 15 min."""
    b, a = _counts(before), _counts(after)
    out = []
    for table, n in b.items():
        if table not in a:
            out.append(f"{table} {n} -> missing")
            continue
        allowed = 0 if table in STRICT_TABLES else SMALL_DROP
        if int(n) - int(a[table]) > allowed:
            out.append(f"{table} {n} -> {a[table]}")
    return out


def counter(metrics, name):
    """One unlabelled sample from Prometheus text, matched by exact name."""
    for line in metrics.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == name:
            return float(parts[1])
    raise Refused(f"no {name} in the metrics")


# Ceiling: one floor for all hours. Uplinks are bursty and follow the fleet's
# schedule, so a 5-minute window can dip below a quarter of the baseline with
# nothing wrong. If that false-rolls-back, compare with the same hour of the
# previous day (from Prometheus) instead of the minutes before the deploy.
RATE_FLOOR = 0.25
MIN_BASELINE = 0.05  # msgs/s; below this there's nothing to compare against


def rate_ok(baseline, now):
    return baseline < MIN_BASELINE or now >= RATE_FLOOR * baseline


def main(argv):
    cmd, *args = argv
    if cmd == "current-image":
        path, service = args
        print(current_image(open(path).read(), service))
    elif cmd == "swap-image":
        path, service, new_image = args
        out = swap_image(open(path).read(), service, new_image)
        with open(path, "w") as f:
            f.write(out)
    elif cmd == "counts-dropped":  # exit 1 and name them if any count fell
        before, after = args
        dropped = counts_dropped(open(before).read(), open(after).read())
        if dropped:
            raise SystemExit("counts dropped: " + ", ".join(dropped))
    elif cmd == "counter":  # metrics text on stdin
        (name,) = args
        print(counter(sys.stdin.read(), name))
    elif cmd == "rate-ok":  # exit 1 if the rate fell below the floor
        baseline, now = map(float, args)
        if not rate_ok(baseline, now):
            raise SystemExit(f"uplinks at {now:.3f}/s, under {RATE_FLOOR:.0%} "
                             f"of the {baseline:.3f}/s baseline")
    else:
        raise SystemExit(f"unknown command {cmd!r}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Refused as e:
        raise SystemExit(f"refused: {e}")
