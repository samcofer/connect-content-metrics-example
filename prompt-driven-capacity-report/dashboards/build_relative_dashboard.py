#!/usr/bin/env python3
"""Generate connect-relative-usage.json: which Connect content uses what share of the host.

Companion to connect-capacity.json (absolute capacity / health). This one answers "who is
using the box, relatively": share of memory and CPU per content item and per workload tag,
ranked, with a per-app table of current / average / peak usage against host size.

Data: the attribution exporter (connect_content_* series, job connect-content-exporter) and
node_exporter (job node). Run:

    python3 build_relative_dashboard.py            # writes connect-relative-usage.json next to this file
    python3 build_relative_dashboard.py -o out.json

Check every query against a Prometheus:

    python3 check_queries.py --prom http://127.0.0.1:9090 --dashboard connect-relative-usage.json

No third-party dependencies (stdlib only).
"""
from __future__ import annotations

import argparse
import json
import pathlib

METRICS = {
    "rss": "connect_content_rss_bytes",
    "cpu": "connect_content_cpu_cores",
    "reported_rss": "connect_content_reported_rss_bytes",
    "unattributed_rss": "connect_content_unattributed_rss_bytes",
    "mem_total": "node_memory_MemTotal_bytes",
    "mem_available": "node_memory_MemAvailable_bytes",
    "cpu_seconds": "node_cpu_seconds_total",
}
NAME, WL = "content_name", "workload"
NODE_JOB = 'job="node"'

DASHBOARD_UID = "connect-relative-usage"
DASHBOARD_TITLE = "Connect relative resource usage"
CAPACITY_UID = "connect-capacity"  # sibling dashboard (build_dashboard.py)
DASHBOARD_TAGS = ["posit-connect", "capacity", "telemetry-lab"]

M = METRICS
PROM = {"type": "prometheus", "uid": "${prom}"}
SEL = f'{{{WL}=~"$workload", {NAME}=~"$content_name"}}'


def by(key: str, *labels: str) -> str:
    """sum by (labels) of a content metric, filtered by the dashboard variables."""
    return f'sum by ({", ".join(labels)}) ({M[key]}{SEL})'


def host(key: str) -> str:
    return f'sum({M[key]}{{{NODE_JOB}}})'


def dd(text_: str) -> str:
    return f" Datadog equivalent: {text_}"


DD_NS = "<ns>.connect_content_"  # OpenMetrics check namespace + metric (see datadog-mapping.md)

# Fixed colours: an app keeps its colour in every panel (pies, stacked series, bar gauges) instead of
# Grafana's index-based palette, which repaints series when the set changes. Dark-theme steps of a
# CVD-checked categorical palette. A workload tag that holds a single app wears that app's colour;
# production (several apps) gets the one hue no app uses. Content not listed here is drawn in the
# neutral OTHER_COLOUR (Grafana's palette would hand it a hue that an app already wears).
OTHER_COLOUR = "#8e8e8e"
APP_COLOURS = {
    "search-svc": "#338ced",        # blue
    "geo-svc": "#e76624",           # orange
    "lookup-svc": "#0aac23",        # green
    "nightly-batch": "#e24d8b",     # magenta
    "sandbox-dev": "#00a888",       # aqua
    "resource-burner": "#d28e05",   # yellow
    "fastapi-load-app": "#9887ef",  # violet
}
WORKLOAD_COLOURS = {
    "production": "#eb6263",        # red
    "dev-test": APP_COLOURS["sandbox-dev"],
    "analytics": APP_COLOURS["resource-burner"],
    "load-test": APP_COLOURS["fastapi-load-app"],
    "untagged": OTHER_COLOUR,       # content without a workload tag
}


OTHER = {"mode": "fixed", "fixedColor": OTHER_COLOUR}  # field-config default for unlisted series


def colour_overrides(colours: dict, regex_suffix: str = "") -> list:
    """Field overrides that pin each series name to a fixed colour.

    regex_suffix="" matches the display name exactly; otherwise byRegexp ^name<suffix>$ (e.g. " .*" for
    legends such as "search-svc measured").
    """
    out = []
    for name, colour in colours.items():
        matcher = ({"id": "byName", "options": name} if not regex_suffix
                   else {"id": "byRegexp", "options": f"^{name}{regex_suffix}$"})
        out.append({"matcher": matcher,
                    "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": colour}}]})
    return out

# ---------------------------------------------------------------------------
# Panel helpers
# ---------------------------------------------------------------------------


def target(expr: str, legend: str = "", ref: str = "A", instant: bool = False, fmt: str = "time_series") -> dict:
    return {"datasource": PROM, "refId": ref, "expr": expr, "legendFormat": legend or "__auto",
            "range": not instant, "instant": instant, "format": fmt}


def pie(title: str, expr: str, legend: str, desc: str, unit: str, colours: dict, w: int = 6, h: int = 9,
        labels: tuple = ("percent",)) -> dict:
    return {
        "type": "piechart", "title": title, "description": desc, "datasource": PROM,
        "targets": [target(expr, legend, instant=True)], "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 2, "color": OTHER},
                        "overrides": colour_overrides(colours)},
        "options": {
            "pieType": "donut",
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "displayLabels": list(labels),
            "legend": {"displayMode": "table", "placement": "right", "showLegend": True,
                       "values": ["value", "percent"]},
            "tooltip": {"mode": "single", "sort": "none"},
        },
    }


def pct_timeseries(title: str, expr: str, legend: str, desc: str, unit: str, w: int = 24, h: int = 9) -> dict:
    # Legend as a table on the right: one row per app, so every series stays visible at this height.
    return {
        "type": "timeseries", "title": title, "description": desc, "datasource": PROM,
        "targets": [target(expr, legend)], "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit, "color": OTHER, "custom": {
            "drawStyle": "line", "lineWidth": 1, "fillOpacity": 70, "showPoints": "never", "spanNulls": False,
            "stacking": {"mode": "percent", "group": "A"}}}, "overrides": colour_overrides(APP_COLOURS)},
        "options": {"legend": {"displayMode": "table", "placement": "right", "showLegend": True,
                               "calcs": ["mean", "max", "lastNotNull"], "sortBy": "Mean", "sortDesc": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def bargauge(title: str, expr: str, desc: str, unit: str, w: int = 12, h: int = 8) -> dict:
    return {
        "type": "bargauge", "title": title, "description": desc, "datasource": PROM,
        "targets": [target(f"sort_desc({expr})", "{{" + NAME + "}}", instant=True)], "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 2, "min": 0, "color": OTHER},
                        "overrides": colour_overrides(APP_COLOURS)},
        "options": {"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                    "valueMode": "text", "namePlacement": "left", "sizing": "auto",
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    }


def stat(title: str, expr: str, desc: str, unit: str, w: int = 6, h: int = 4, instant: bool = False) -> dict:
    return {
        "type": "stat", "title": title, "description": desc, "datasource": PROM,
        "targets": [target(expr, title, instant=instant)], "_w": w, "_h": h,
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 1,
                                     "thresholds": {"mode": "absolute", "steps": [{"color": "blue", "value": None}]}},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value", "graphMode": "area", "textMode": "value_and_name", "justifyMode": "auto"},
    }


def row(title: str) -> dict:
    return {"type": "row", "title": title, "collapsed": False, "panels": [], "_w": 24, "_h": 1}


# ---------------------------------------------------------------------------
# Table: one row per content item, instant queries merged on (content_name, workload)
# ---------------------------------------------------------------------------
def current_workload() -> str:
    """content_name -> workload (value 1): the app's current series, else its newest series in the range.

    Re-tagging an app starts a new series, so the old one (e.g. workload="untagged") stays inside
    $__range. Grouping avg / peak by workload would return it as a second row for the same app;
    grouping by content_name and joining this keeps one row per app, labelled with its current tag.
    The fallback keeps a scheduled job that is between runs (no current series) in the table.
    """
    rss = f'{M["rss"]}{SEL}'
    now = f"group by ({NAME}, {WL}) ({rss})"
    newest = (f"group by ({NAME}, {WL}) (topk by ({NAME}) (1, max by ({NAME}, {WL}) "
              f"(max_over_time(timestamp({rss})[$__range:]))))")
    return f"({now} or on ({NAME}) {newest})"


def over_range(fn: str, key: str) -> str:
    """avg / max of the per-app sum over the dashboard range, labelled with the app's current workload."""
    return f"{fn}(({by(key, NAME)})[$__range:]) * on ({NAME}) group_left ({WL}) {current_workload()}"


# (refId, column title, unit, column width px, expr). avg / peak are range-reduced over the
# dashboard range in PromQL (subquery over the per-app sum), so every column is an instant
# table query and the "merge" transformation can join them on the label columns. Widths
# add up to ~1450 px so every column fits a 1600 px wide browser.
def table_columns() -> list:
    rss, cpu, rep = by("rss", NAME, WL), by("cpu", NAME, WL), by("reported_rss", NAME, WL)
    return [
        ("A", "CPU cores now", "short", 100, cpu),
        ("B", "CPU cores avg", "short", 100, over_range("avg_over_time", "cpu")),
        ("C", "CPU cores peak", "short", 100, over_range("max_over_time", "cpu")),
        ("D", "RSS now", "bytes", 110, rss),
        ("E", "RSS avg", "bytes", 110, over_range("avg_over_time", "rss")),
        ("F", "RSS peak", "bytes", 110, over_range("max_over_time", "rss")),
        ("G", "% of host memory", "percentunit", 220, f"{rss} / scalar({host('mem_total')})"),
        ("H", "% of attributed RSS", "percentunit", 130, f"{rss} / scalar(sum({M['rss']}))"),
        ("I", "Connect-reported / measured RSS", "percentunit", 150, f"{rep} / {rss}"),
    ]


def usage_table() -> dict:
    cols = table_columns()
    overrides = [{"matcher": {"id": "byName", "options": title},
                  "properties": [{"id": "unit", "value": unit}, {"id": "decimals", "value": 2},
                                 {"id": "custom.width", "value": width}]}
                 for _, title, unit, width, _ in cols]
    overrides += [{"matcher": {"id": "byName", "options": name},
                   "properties": [{"id": "custom.width", "value": width}]}
                  for name, width in (("Content", 170), ("Workload", 110))]
    overrides.append({"matcher": {"id": "byName", "options": "% of host memory"},
                      "properties": [{"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}},
                                     {"id": "min", "value": 0}, {"id": "max", "value": 1}]})
    rename = {f"Value #{ref}": title for ref, title, _, _, _ in cols}
    rename.update({NAME: "Content", WL: "Workload"})
    order = {NAME: 0, WL: 1, **{f"Value #{ref}": i + 2 for i, (ref, *_) in enumerate(cols)}}
    return {
        "type": "table", "title": "Per-app usage: current, average, peak, share of host",
        "description": "One row per content item, labelled with its current workload tag (an app re-tagged "
                       "inside the time range still shows once). Now = current value; avg and peak = reduced over "
                       "the dashboard time range (PromQL avg_over_time / max_over_time subquery on the per-app "
                       "sum). % of host memory = measured RSS / node MemTotal; % of attributed RSS = share of all "
                       "attributed content RSS (ignores the variable filter); last column = Connect-reported RSS / "
                       "measured subtree RSS (below 100% = Connect undercounts). A scheduled job between runs "
                       "shows avg/peak only."
                       + dd(f"Table widget, rows by {{content_name}}, columns {DD_NS}cpu_cores / rss_bytes "
                            "with last / avg / max aggregators, plus formulas against system.mem.total."),
        "datasource": PROM,
        "targets": [target(expr, "", ref, instant=True, fmt="table") for ref, _, _, _, expr in cols],
        "_w": 24, "_h": 11,
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"},
                                                "minWidth": 80, "wrapHeaderText": True}},
                        "overrides": overrides},
        "options": {"showHeader": True, "cellHeight": "sm",
                    "sortBy": [{"displayName": "RSS now", "desc": True}]},
        "transformations": [
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {"excludeByName": {"Time": True}, "indexByName": order,
                                           "renameByName": rename}},
        ],
    }


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
def panels_spec() -> list:
    n_legend, wl_legend = "{{" + NAME + "}}", "{{" + WL + "}}"
    busy = f'1 - avg(rate({M["cpu_seconds"]}{{{NODE_JOB}, mode="idle"}}[$__rate_interval]))'
    return [
        row("Share now"),
        pie("Memory share by app", by("rss", NAME), n_legend,
            "Measured process-subtree RSS per content item, current value, as a share of the selected apps."
            + dd(f"Pie chart widget, sum:{DD_NS}rss_bytes{{$workload,$content_name}} by {{content_name}}."),
            "bytes", APP_COLOURS, w=12),
        pie("CPU share by app", by("cpu", NAME), n_legend,
            "CPU cores in use per content item, current value, as a share of the selected apps."
            + dd(f"Pie chart widget, sum:{DD_NS}cpu_cores{{$workload,$content_name}} by {{content_name}}."),
            "short", APP_COLOURS, w=12),
        pie("Memory share by workload tag", by("rss", WL), wl_legend,
            "Measured RSS summed by the Connect tag category 'workload' (production / dev-test / analytics / load-test)."
            + dd(f"Pie chart widget, sum:{DD_NS}rss_bytes{{*}} by {{workload}}."),
            "bytes", WORKLOAD_COLOURS, w=12, h=8, labels=("name", "percent")),
        pie("CPU share by workload tag", by("cpu", WL), wl_legend,
            "CPU cores summed by the Connect tag category 'workload'."
            + dd(f"Pie chart widget, sum:{DD_NS}cpu_cores{{*}} by {{workload}}."),
            "short", WORKLOAD_COLOURS, w=12, h=8, labels=("name", "percent")),
        row("Share over time"),
        pct_timeseries("Relative memory over time", by("rss", NAME), n_legend,
                       "Each app's RSS as a percentage of the selected apps' total (100% stacked). The tooltip and "
                       "legend show absolute bytes."
                       + dd(f"Timeseries widget, area display, sum:{DD_NS}rss_bytes by {{content_name}} divided by the "
                            "ungrouped sum in a formula."),
                       "bytes"),
        pct_timeseries("Relative CPU over time", by("cpu", NAME), n_legend,
                       "Each app's CPU cores as a percentage of the selected apps' total (100% stacked). The tooltip and "
                       "legend show absolute cores."
                       + dd(f"Timeseries widget, area display, sum:{DD_NS}cpu_cores by {{content_name}} divided by the "
                            "ungrouped sum in a formula."),
                       "short"),
        row("Per-app detail"),
        usage_table(),
        bargauge("RSS ranking", by("rss", NAME),
                 "Apps ranked by current measured RSS." + dd(f"Top List widget, sum:{DD_NS}rss_bytes by {{content_name}}."),
                 "bytes"),
        bargauge("CPU ranking", by("cpu", NAME),
                 "Apps ranked by current CPU cores." + dd(f"Top List widget, sum:{DD_NS}cpu_cores by {{content_name}}."),
                 "short"),
        row("Host context"),
        stat("Attributed RSS (all content)", f'sum({M["rss"]})',
             "Total measured RSS of every Connect content process tree (ignores the variable filter)."
             + dd(f"Query Value widget, sum:{DD_NS}rss_bytes{{*}}."), "bytes"),
        stat("Unattributed RSS", f'sum({M["unattributed_rss"]})',
             "Host used memory minus attributed content RSS: Connect server, OS, everything else."
             + dd(f"Query Value widget, {DD_NS}unattributed_rss_bytes."), "bytes"),
        stat("MemAvailable", host("mem_available"),
             "Kernel estimate of memory available without swapping (node_exporter)."
             + dd("Query Value widget, system.mem.usable."), "bytes"),
        stat("Host CPU busy", busy,
             "Share of all host CPUs not idle, averaged across cores."
             + dd("Query Value widget, 100 - avg:system.cpu.idle."), "percentunit"),
    ]


def layout() -> list:
    out, x, y, row_h, pid = [], 0, 0, 0, 1
    for p in panels_spec():
        w, h = p.pop("_w"), p.pop("_h")
        if x + w > 24:
            x, y, row_h = 0, y + row_h, 0
        p["id"] = pid
        pid += 1
        p["gridPos"] = {"h": h, "w": w, "x": x, "y": y}
        out.append(p)
        x += w
        row_h = max(row_h, h)
        if p["type"] == "row":
            x, y, row_h = 0, y + h, 0
    return out


def templating() -> list:
    def query_var(name, label, query):
        return {"name": name, "label": label, "type": "query", "datasource": PROM,
                "definition": query, "query": {"query": query, "refId": f"{name}-var", "qryType": 1},
                "refresh": 2, "sort": 1, "regex": "", "hide": 0, "multi": True, "includeAll": True,
                "allValue": ".*", "current": {"selected": True, "text": ["All"], "value": ["$__all"]}, "options": []}

    return [
        {"name": "prom", "label": "Prometheus", "type": "datasource", "query": "prometheus", "current": {},
         "hide": 0, "refresh": 1, "regex": "", "options": [], "includeAll": False, "multi": False},
        query_var(WL, "Workload tag", f'label_values({M["rss"]}, {WL})'),
        query_var(NAME, "Content", f'label_values({M["rss"]}{{{WL}=~"$workload"}}, {NAME})'),
    ]


def build() -> dict:
    return {
        "uid": DASHBOARD_UID,
        "title": DASHBOARD_TITLE,
        "description": "Relative resource usage per Posit Connect content item and workload tag on one host. "
                       "Every panel description names the Datadog equivalent.",
        "tags": DASHBOARD_TAGS,
        "timezone": "utc",
        "editable": True,
        "graphTooltip": 1,
        "refresh": "30s",
        "time": {"from": "now-1h", "to": "now"},
        "schemaVersion": 41,
        "version": 1,
        "templating": {"list": templating()},
        "annotations": {"list": [
            {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
             "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"}]},
        "panels": layout(),
        "links": [{"title": "Connect capacity and health", "type": "link", "url": f"/d/{CAPACITY_UID}",
                   "icon": "dashboard", "keepTime": True, "includeVars": False, "targetBlank": False,
                   "tags": [], "asDropdown": False, "tooltip": "Absolute capacity / health view"}],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", default=str(pathlib.Path(__file__).with_name("connect-relative-usage.json")))
    args = ap.parse_args()
    dash = build()
    pathlib.Path(args.output).write_text(json.dumps(dash, indent=2) + "\n")
    n = sum(1 for p in dash["panels"] if p["type"] != "row")
    print(f"wrote {args.output}: {n} panels")


if __name__ == "__main__":
    main()
