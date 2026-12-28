#!/usr/bin/env python3
"""promtool tests for prometheusrule-disk-health.yaml. Needs Docker and PyYAML. CI does not run it.

    python3 scripts/disk-health-rules.test.py
"""
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/monitoring/kube-prometheus-stack/app/prometheusrule-disk-health.yaml"


def d(name, host, disk, val, media="hdd", typ="ata", extra=""):
    return {"series": f'{name}{{host="{host}",instance="{host}",disk_id="{disk}",device="/dev/{disk}",disk_type="{typ}",media_type="{media}"{extra}}}', "values": val}
def up(host): return {"series": f'node_uname_info{{host="{host}",platform="proxmox"}}', "values": "1x4000"}
N = 6100
C = lambda v: f"{v}x{N}"
def disk(h, k, health="passed", **kw):
    ok = health is not None
    s = [d("proxmox_disk_info", h, k, C(1), **kw), d("proxmox_disk_smart_collect_success", h, k, C(1 if ok else 0), **kw)]
    if ok:
        s.append(d("proxmox_disk_smart_health", h, k, C(1 if health == "passed" else 0), extra=f',status="{health}"', **kw))
    else:
        s.append(d("proxmox_disk_smart_health", h, k, C(0), **kw))
    return s
def lab(h, k, media="hdd", typ="ata"):
    return f'host_disk:smart_state{{host="{h}",disk_id="{k}",disk_type="{typ}",media_type="{media}"}}'
def state(at, items):
    return {"expr": "host_disk:smart_state", "eval_time": at, "exp_samples": [{"labels": l, "value": v} for l, v in items]}
def al(at, name, alerts):
    return {"eval_time": at, "alertname": name, "exp_alerts": [{"exp_labels": a} for a in alerts]}
def A(sev, h=None, k=None, **kw):
    x = {"severity": sev}
    if h: x.update(host=h, instance=h)
    if k: x["disk_id"] = k
    x.update(kw)
    return x

tests = []
# 1. state priority and verdicts
s = [up("a")]
s += disk("a", "ok")
s += disk("a", "bad", "failed")
s += disk("a", "badpend", "failed") + [d("proxmox_disk_smart_current_pending_sectors", "a", "badpend", C(8))]
s += disk("a", "realloc") + [d("proxmox_disk_smart_reallocated_sectors", "a", "realloc", C(8))]
s += disk("a", "blind", None)
s += disk("a", "unk", "unknown")
s += disk("a", "hot") + [d("proxmox_disk_temperature_celsius", "a", "hot", C(51))]
s += disk("a", "warm") + [d("proxmox_disk_temperature_celsius", "a", "warm", C(50))]
s += disk("a", "tmo") + [d("proxmox_disk_smart_command_timeout", "a", "tmo", C(3000))]
s += disk("a", "crc") + [d("proxmox_disk_smart_udma_crc_errors", "a", "crc", C(9))]
s += [d("proxmox_disk_info", "a", "zd0", C(1))]
tests.append({"interval": "1m", "input_series": s, "promql_expr_test": [state("10m", [
  (lab("a","ok"),0),(lab("a","bad"),2),(lab("a","badpend"),2),(lab("a","realloc"),0),(lab("a","blind"),-1),(lab("a","unk"),-1),
  (lab("a","hot"),1),(lab("a","warm"),0),(lab("a","tmo"),0),(lab("a","crc"),0)])],
  "alert_rule_test": [
   al("9m","HostDiskSmartFailing",[]),
   al("15m","HostDiskSmartFailing",[A("critical","a","bad"),A("critical","a","badpend")]),
   al("40m","HostDiskUnreadableSectors",[A("warning","a","badpend")]),
   al("40m","HostDiskHot",[A("warning","a","hot")]),
   al("2h","HostDiskDefectsGrowing",[]),
   al("7h","HostDiskSmartUnreadable",[A("warning","a","blind")]),
   al("2h","HostDiskSmartNoData",[]),
   al("2h","HostDiskSmartMetricsMissing",[]),
  ]})
# 2. growth: two attributes on one disk, both reported; clears after a day
grow = f"0x60 4x60 4x2000"
s = [up("a")] + disk("a","g") + [d("proxmox_disk_smart_reallocated_sectors","a","g",grow), d("proxmox_disk_smart_reported_uncorrectable_errors","a","g",grow)]
tests.append({"interval":"1m","input_series":s,"alert_rule_test":[
  al("50m","HostDiskDefectsGrowing",[]),
  al("90m","HostDiskDefectsGrowing",[A("warning","a","g",attribute="reallocated_sectors"),A("warning","a","g",attribute="reported_uncorrectable")]),
  al("27h","HostDiskDefectsGrowing",[])]})
# 3. whole host blind, usb disk ignored, another host fine
s = [up("a"),up("b")] + disk("a","x",None) + disk("a","usb-v",None) + disk("b","y") + disk("b","usb-v",None)
tests.append({"interval":"1m","input_series":s,"alert_rule_test":[
  al("20m","HostDiskSmartNoData",[]),
  al("40m","HostDiskSmartNoData",[{"severity":"warning","host":"a"}]),
  al("7h","HostDiskSmartUnreadable",[])]})
# 4. every series gone
tests.append({"interval":"1m","input_series":[up("a")],"alert_rule_test":[al("40m","HostDiskSmartNoData",[{"severity":"warning"}])]})
# 5. one disk disappears; a host that goes down does not alert
def cut(series, n):
    for x in series: x["values"] = x["values"].split("x")[0] + f"x{n} stale"
    return series
s = [up("a")] + disk("a","stay") + cut(disk("a","gone"),60)
s += cut([up("b")],60) + cut(disk("b","dead"),60)
tests.append({"interval":"1m","input_series":s,"alert_rule_test":[
  al("80m","HostDiskSmartMetricsMissing",[]),
  al("100m","HostDiskSmartMetricsMissing",[A("warning","a","gone")])]})
# 6. collector stale
s = [{"series":'node_textfile_mtime_seconds{host="a",instance="a",file="/x/proxmox_disk.prom"}',"values":"0x120"}]
tests.append({"interval":"1m","input_series":s,"alert_rule_test":[
  al("25m","HostDiskSmartCollectorStale",[]), al("35m","HostDiskSmartCollectorStale",[A("warning","a")])]})
# 7. wear and thin pool
s = [up("a")] + disk("a","n",media="ssd",typ="nvme") + [d("proxmox_disk_smart_percentage_used","a","n",C(100),media="ssd",typ="nvme"), d("proxmox_disk_smart_critical_warning","a","n",C(0),media="ssd",typ="nvme")]
s += [d("proxmox_disk_temperature_celsius","a","n",C(60),media="ssd",typ="nvme")]
s += [{"series":'proxmox_lvm_thinpool_data_percent{host="a",instance="a",vg="pve",lv="data"}',"values":C(90)},
      {"series":'proxmox_lvm_thinpool_metadata_percent{host="a",instance="a",vg="pve",lv="data"}',"values":C(81)}]
tests.append({"interval":"1m","input_series":s,"promql_expr_test":[state("5m",[(lab("a","n","ssd","nvme"),1)])],"alert_rule_test":[
  al("2h","HostDiskWornOut",[A("warning","a","n")]),
  al("2h","HostDiskSmartFailing",[]),
  al("2h","HostDiskHot",[]),
  al("40m","HostLvmThinPoolFilling",[{"severity":"warning","host":"a","instance":"a","vg":"pve","lv":"data","space":"data"},{"severity":"warning","host":"a","instance":"a","vg":"pve","lv":"data","space":"metadata"}])]})
# 9. a stopped collector leaves its file behind: passed turns unknown, failing stays
def mtime(h, values):
    return {"series": f'node_textfile_mtime_seconds{{host="{h}",instance="{h}",file="/x/proxmox_disk.prom"}}', "values": values}
s = [up("a"), up("b"), mtime("a", "0x200"), mtime("b", "0+60x200")]
s += disk("a", "ok") + disk("a", "bad", "failed") + disk("b", "live")
tests.append({"interval": "1m", "input_series": s, "promql_expr_test": [
    state("10m", [(lab("a", "ok"), 0), (lab("a", "bad"), 2), (lab("b", "live"), 0)]),
    state("40m", [(lab("a", "ok"), -1), (lab("a", "bad"), 2), (lab("b", "live"), 0)])]})
# 10. reallocated and grown defects: degraded only while rising, also across a device
# rename; other counters at any steady value; wear from 90%
def moved(name, k, before, after):
    a = d(name, "a", k, before)
    b = d(name, "a", k, after)
    b["series"] = b["series"].replace(f"/dev/{k}", f"/dev/{k}2")
    return [a, b]
s = [up("a")]
s += disk("a", "rise") + [d("proxmox_disk_smart_reallocated_sectors", "a", "rise", "0x60 4x6000")]
s += disk("a", "sas") + [d("proxmox_disk_smart_scsi_grown_defect_list", "a", "sas", "2x60 5x6000")]
s += disk("a", "mv") + moved("proxmox_disk_smart_reallocated_sectors", "mv", "0x60 stale", "_x61 7x6000")
for k, n in [("unc", "reported_uncorrectable_errors"), ("su", "scsi_uncorrected_errors"), ("me", "media_errors")]:
    s += disk("a", k) + [d(f"proxmox_disk_smart_{n}", "a", k, "1x6100")]
for k, v in [("w89", 89), ("w90", 90)]:
    s += disk("a", k) + [d("proxmox_disk_smart_percentage_used", "a", k, f"{v}x6100")]
def only(at, items):
    return [{"expr": f'host_disk:smart_state{{disk_id="{k}"}}', "eval_time": at, "exp_samples": [{"labels": lab("a", k), "value": v}]} for k, v in items]
steady = [("unc", 1), ("su", 1), ("me", 1), ("w89", 0), ("w90", 1)]
tests.append({"interval": "1m", "input_series": s,
    "promql_expr_test": only("30m", [("rise", 0), ("sas", 0)] + steady)
        + only("2h", [("rise", 1), ("sas", 1), ("mv", 1)])
        + only("90h", [("rise", 0), ("sas", 0), ("mv", 0)] + steady),
    "alert_rule_test": [al("2h", "HostDiskDefectsGrowing", [
        A("warning", "a", "rise", attribute="reallocated_sectors"), A("warning", "a", "sas", attribute="grown_defect_list"),
        A("warning", "a", "mv", attribute="reallocated_sectors")])]})
# 11. a disk_id that changes on the same device is not a missing disk
s = [up("a")] + disk("a", "stay") + cut(disk("a", "old"), 60)
new = disk("a", "new")
for x in new:
    x["series"] = x["series"].replace("/dev/new", "/dev/old")
    x["values"] = "_x61 " + x["values"].split("x")[0] + "x300"
tests.append({"interval": "1m", "input_series": s + new, "alert_rule_test": [al("100m", "HostDiskSmartMetricsMissing", [])]})
# 12. SAS hard disks are too hot above 60, SATA above 50
s = [up("a")]
for k, t, typ in [("sas55", 55, "scsi"), ("sas61", 61, "scsi"), ("sata55", 55, "ata")]:
    s += disk("a", k, typ=typ) + [d("proxmox_disk_temperature_celsius", "a", k, C(t), typ=typ)]
tests.append({"interval": "1m", "input_series": s,
    "promql_expr_test": [state("10m", [(lab("a", "sas55", typ="scsi"), 0), (lab("a", "sas61", typ="scsi"), 1), (lab("a", "sata55"), 1)])],
    "alert_rule_test": [al("40m", "HostDiskHot", [A("warning", "a", "sas61"), A("warning", "a", "sata55")])]})
# 13. every disk that is not healthy has one reason, the most severe
def why(at, k, text):
    items = [] if text is None else [{"labels": f'host_disk:smart_reason{{host="a",disk_id="{k}",why="{text}"}}', "value": 1}]
    return {"expr": f'host_disk:smart_reason{{disk_id="{k}"}}', "eval_time": at, "exp_samples": items}
s = [up("a")] + disk("a", "ok") + disk("a", "bad", "failed") + disk("a", "blind", None)
s += disk("a", "two") + [d("proxmox_disk_smart_current_pending_sectors", "a", "two", C(8)), d("proxmox_disk_temperature_celsius", "a", "two", C(55))]
s += disk("a", "hot") + [d("proxmox_disk_temperature_celsius", "a", "hot", C(55))]
tests.append({"interval": "1m", "input_series": s, "promql_expr_test": [
    why("10m", "ok", None), why("10m", "bad", "drive says it is failing"), why("10m", "blind", "no SMART data"),
    why("10m", "two", "pending sectors"), why("10m", "hot", "too hot")]})
# 8. zfs
def z(h,p,st,v,plat="proxmox"): return {"series":f'node_zfs_zpool_state{{host="{h}",instance="{h}",zpool="{p}",state="{st}",platform="{plat}"}}',"values":v}
s = [up("a"), z("a","deg","degraded",C(1)), z("a","deg","online",C(0)), z("a","ok","online",C(1)), z("a","ok","degraded",C(0)),
     z("a","gone","online","1x60 stale"), z("ct","deg","degraded",C(1),"plex")]
tests.append({"interval":"1m","input_series":s,"alert_rule_test":[
  al("10m","HostZfsPoolNotOnline",[{"severity":"critical","host":"a","instance":"a","zpool":"deg"}]),
  al("80m","HostZfsPoolMetricsMissing",[]),
  al("100m","HostZfsPoolMetricsMissing",[{"severity":"warning","host":"a","instance":"a","zpool":"gone"}])]})

spec = yaml.safe_load(RULE.read_text().replace("$$", "$"))["spec"]
for group in spec["groups"]:
    for rule in group["rules"]:
        rule.pop("annotations", None)

with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
    pathlib.Path(tmp, "rules.yml").write_text(yaml.safe_dump(spec, width=1000))
    suite = {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": tests}
    pathlib.Path(tmp, "tests.yml").write_text(yaml.safe_dump(suite, width=1000))
    pathlib.Path(tmp).chmod(0o755)
    for args in (["check", "rules", "rules.yml"], ["test", "rules", "tests.yml"]):
        run = ["docker", "run", "--rm", "-v", f"{tmp}:/w", "-w", "/w", "--entrypoint", "/bin/promtool"]
        if subprocess.run(run + ["prom/prometheus:latest", *args]).returncode:
            sys.exit(1)
