#!/usr/bin/env python3
"""维修单位扫码门户：钉钉 AI 表格 → 每家维修单位一个手机页 + 二维码。

数据来源（钉钉 AI 表格「维修申报」Base）：
  申请单 gWiKpbQ     —— 分派维修单位（多选）、审批编号、校区、地址、申请人、电话、维修申报信息
  维修清单 hERWDMS   —— 审批编号 + 维修单位名称（关联）→ 是否已维修、金额、明细、完成日期
  维修单位 x6A7uhs   —— 单位名 ↔ recordId
  维修品类 D9FRc59   —— 品类名

联动口径（实测确认）：
  同一审批编号 + 同一维修单位 = 一条维修清单行。多单位单会在清单里落成多行，
  故「(审批编号, 单位)」是唯一可判「这家单位是否已报单/已维修」的键。

用法：
  python build_portal.py            # 拉数据 + 出页面 + 出全部单位二维码
  python build_portal.py --unit 强记女工   # 只出这一家的页面与二维码
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote as urlquote

# 找 repair-qr-dispatch 的 _dws（换电脑/换用户名也要能跑，别写死用户目录）
_HERE = Path(__file__).resolve().parent
for _cand in (
    _HERE.parent.parent / "repair-qr-dispatch" / "scripts",   # 技能目录同级
    Path.home() / ".workbuddy" / "skills" / "repair-qr-dispatch" / "scripts",
):
    if (_cand / "_dws.py").exists():
        sys.path.insert(0, str(_cand))
        break
try:
    from _dws import DwsError, run as dws_run  # noqa: E402
except Exception:  # noqa: BLE001
    # 云端（GitHub Actions / Linux）没有 dws，也不需要：
    # cloud_sync.py 会把 q_all 换掉，数据来自钉钉工作流推送。
    # 这里给个占位，保证本模块能被 import、页面模板和渲染逻辑可复用。
    class DwsError(Exception):
        pass

    def dws_run(*_a, **_k):
        raise DwsError("当前环境没有 dws（云端模式请走 cloud_sync.py）")

BASE = "dQPGYqjpJYg0E1RXU9102E0MWakx1Z5N"
T_APP, T_LIST, T_UNIT, T_CAT = "gWiKpbQ", "hERWDMS", "x6A7uhs", "D9FRc59"

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
DATA = ROOT / "data"
QRDIR = ROOT / "qr"

# 申请单字段
F_APP_NO = "3Q64l6H"
F_APP_UNITS = "kgzN9LD"
F_APP_INFO = "mLOs0Jb"
F_APP_AREA = "Ua9U9Xe"
F_APP_ADDR = "axqE1Ff"
F_APP_APPLICANT = "xzhAiNN"
F_APP_PHONE = "poDlvYt"
F_APP_APPLY_DATE = "PsxHvQG"
F_APP_DISPATCH_DATE = "OkPCGuq"
F_APP_QRURL = "WR1A5Do"

# 清单字段
F_L_NO = "nvxwOod"
F_L_UNIT = "E3hr9GN"
F_L_TOTAL = "hxswFgC"
F_L_TAX = "UsEbrlq"
F_L_REMOTE = "aXXxSpd"
F_L_DONE_DATE = "QJne8xd"
F_L_FILL_TIME = "CpA01Q5"
F_L_SIGN = "u8c0s3D"
F_L_INFO = "zaGEeJT"
F_L_AREA = "JUrNPpw"
F_L_LINES = {
    1: dict(cat="IlGvwxU", qty="XLRfS2z", price="qp1Ubwn", labor="K1aXpUa",
            amount="ADfhFow", loc="ZLWea6c", desc="RsXAq1y"),
    2: dict(cat="fEMZcjb", qty="kwyxqs2", price="RRD42t1", labor="jJNJwVl",
            amount="rQOgKI5", loc="HAwKPXm", desc="caWKkoM"),
    3: dict(cat="V9Tt2rh", qty="HvmHqgw", price="zoCyd6m", labor="fVxjNAP",
            amount="toIeZ3x", loc="v0YKBa4", desc="w5mT8G9"),
}

# =====================================================================
# 维修负责人（国锴装饰专用，2026-12-16）
# 按钉钉「校区」字段智能匹配：命中表1→陈路，表2→杨建华，都没有→张飞。
# 校区字段形如「川渝事业部-新都大区-新都东区区域校-新都电子路中心校」，
# 表里是短名「新都电子路中心校」，且存在一字之差（订单"上都" vs 表"上郡"），
# 故匹配策略：整串/分段精确包含优先 → difflib 相似度兜底（阈值 0.80）。
# =====================================================================
OWNER_DEFAULT = "张飞"
OWNER_UNIT = "国锴装饰"   # 仅此单位页显示负责人与筛选

# 表1：陈路负责的校区
_CHEN_SCHOOLS = """成都创意山小学中心校
成都创意山中学中心校
成都文华中心校
成都府青小学中心校
成都麦浪中学中心校
成都魅力城中心校
成都太阳公元小学中心校
成都昭觉寺中心校
成都万年场中心校
成都龙潭寺中心校
成都锦绣东方中心校
成都青龙场中心校
成都紫荆中心校
成都天府长城中心校
成都金楠中心校
成都金楠行课点
成都簇桥中心校
成都中和中心校
成都大源中心校
成都鹤林中心校
成都新川中心校
成都天府新区南湖半岛中心校
成都华阳中心校（原成都广都中心校）
成都怡心湖中心校
新都大区行政部
新都上郡中学中心校
新都北城一号小学中心校
新都体育场中学中心校
新都静安小学中心校
新都紫瑞小学中心校
新都海贝英语中心校
新都新繁小学中心校
新都新繁中学中心校
青白江新广场中心校
青白江安居路中心校
青白江凤凰湖中心校
双流棠湖中心校
双流东立国际中心校
双流东立国际行课点
双流空港国际中心校
双流体育场中心校
德阳办公区
德阳文庙中心校
德阳万兴中心校
德阳昆山街中心校
德阳莱茵中心校
广汉世纪百盛中心校
广汉天阶行课点
广汉北城云璟中心校
绵竹铜锣湾中心校
德阳龙湾上城中心校
什邡百盛广场中心校
德阳天籁福中心校
乐山春华广场中心校
乐山春华广场行课点
乐山沫若广场中心校
乐山天悦中心校
乐山肖坝行课点
乐山邦泰中心校（新校区）
泸州城北中心校
泸州城北行课点
泸州办公区（城北）
泸州天远广场中心校
泸州龙透关中心校
泸州关口中心校
泸州龙驰广场中心校
泸州鑫洋大厦中心校
自贡东方广场中心校
自贡泰丰国贸中心校
自贡南湖国际中心校
自贡育才中心校"""

# 表2：杨建华负责的校区
_YANG_SCHOOLS = """成都一区办公区
成都光华中心校
成都金沙小学中心校
成都金沙中学中心校
成都金沙行课点
成都万瑞中心校
成都锦江川师中心校
成都锦江川师行课点
成都华熙528小学中心校
成都优品道中心校
成都东湖中心校
成都沙湾中心校
成都北城天街中心校
成都梁家巷中心校
成都九里堤中心校
成都茶店子中心校
成都一品天下中心校
新都电子路中心校
新都雄飞中学中心校
新都雄飞中学行课点
新都五龙山中心校
新都观澜鹭岛小学中心校
新都九龙小学中心校
新都北欧知识城中心校
新都敬成路中心校
新都沪丰中心校
新都丰安中心校
新都绿地城小学中心校
郫都望丛中心校
郫都犀浦中心校
郫都犀浦行课点
郫都龙城国际中心校
郫都时代天街中心校
郫都一里阳光中心校
郫都恒创中学中心校
郫都恒创小学中心校
郫都恒创小学行课点
郫都犀浦实验中心校
郫都思源中心校
彭州南大街中心校
彭州三圣北路中心校
成都二区郫都行政部
温江柳城中心校
温江光华国际中心校
温江成师中心校
温江亚洲湾中心校
温江春天广场中心校
崇州春熙里中心校
崇州春熙里行课点
崇州辰居路中心校
崇州北大资源中心校
龙泉音乐广场中心校
龙泉音乐广场行课点
龙泉吾悦广场中心校
龙泉皇冠国际行课点
龙泉大面中心校
龙泉青台山中心校
龙泉凯旋门中心校
龙泉十陵中心校
南充白塔中心校
南充白塔行课点
南充北湖中心校
南充希望城中心校（希望城行课点）
南充仁和中心校
南充中虹国际中心校
南充北湖行课点2
遂宁区域办公区
遂宁大都会中心校
遂宁康城国际中心校
遂宁康城国际行课点
遂宁康城国际中心校河东行课点仓库
遂宁康城国际中心校河东分裂校仓库
遂宁邮政大厦中心校
遂宁阳光城中心校
遂宁尚城雅庭中心校
合川体育馆中心校
合川老重百中心校
合川濮湖中心校
北碚状元碑中心校
北碚吾悦广场中心校
北碚蔡家中心校
巴南恒大城校区
巴南鱼洞秀街中心校
巴南万达中心校
九龙坡润璟广场中心校
九龙坡石桥铺中心校
九龙坡云领天街中心校
九龙坡办公区
大渡口九宫庙中心校"""

# (归一化短名, 负责人) 有序对；括号别名也作为匹配键（如"原成都广都中心校"）
_OWNER_PAIRS: list[tuple[str, str]] = []
for _block, _own in ((_CHEN_SCHOOLS, "陈路"), (_YANG_SCHOOLS, "杨建华")):
    for _line in _block.splitlines():
        _line = _line.strip()
        if not _line:
            continue
        _OWNER_PAIRS.append((re.sub(r"[\s（()）]", "", _line), _own))
        _m = re.search(r"[（(](.*?)[)）]", _line)
        if _m and _m.group(1).strip():
            _OWNER_PAIRS.append((re.sub(r"\s", "", _m.group(1)), _own))


def owner_of(area: str) -> str:
    """按钉钉校区字段推断维修负责人；匹配不到返回张飞。

    精确包含（整串/分段/后缀组合）优先，命中即取最具体的短名对应负责人；
    都没有则用 difflib 相似度兜底（阈值 0.80），处理"上都/上郡"这类笔误。
    """
    if not area:
        return OWNER_DEFAULT
    segs = [x.strip() for x in re.split(r"[-—/、,，]", area) if x.strip()]
    candidates = list(segs) + [area]
    for i in range(len(segs)):
        candidates.append("".join(segs[i:]))
    candidates = [re.sub(r"[\s（()）]", "", c) for c in candidates]

    # 1) 精确包含：分数=短名长度（越长越具体）
    best_score, best_owner = 0, None
    for short, owner in _OWNER_PAIRS:
        if not short:
            continue
        for c in candidates:
            if short in c and len(short) > best_score:
                best_score, best_owner = len(short), owner
    if best_owner:
        return best_owner
    # 2) 相似度兜底：整段与短名 ratio，取最高且 >=0.80
    try:
        import difflib  # noqa: PLC0415
        for short, owner in _OWNER_PAIRS:
            if not short:
                continue
            for c in segs:
                cn = re.sub(r"[\s（()）]", "", c)
                r = difflib.SequenceMatcher(None, short, cn).ratio()
                if r > best_score and r >= 0.80:
                    best_score, best_owner = r, owner
    except Exception:  # noqa: BLE001
        pass
    return best_owner or OWNER_DEFAULT


# ------------------------------------------------------------------ 拉数
def _dws_retry(*args: str, tries: int = 8, timeout: int = 120) -> dict:
    """调 dws，失败退避重试。

    钉钉 MCP 网关会偶发 `context canceled`（第 4 张表最容易撞上），
    一次抖动就让整轮构建失败、数据停在旧版本。服务是长期跑的，
    必须把这种瞬时错误吸收掉，而不是把失败传给扫码的人。

    只对**网络/取消类**错误重试；参数错、权限错重试也没用，直接抛。

    特别地：**错误消息为空**也要重试。实测 dws 底下的 node 进程偶发崩掉，
    返回 rc!=0 但 stdout/stderr 全空（异常信息里只剩 "dws 执行失败（…）：" 这一行）。
    这种崩溃不是参数问题——参数错一定会带回服务端原文——纯属瞬时故障。

    ## 为什么是 8 次、退避到 30 秒（2026-11-05 现场数据）

    实测 11:23 那一轮：5 次重试（1.2/2.4/3.6/4.8 秒，共约 12 秒）**全部失败**，
    整轮构建报废，扫码页停在旧数据。而 12 分钟后同样的调用连跑 12 次全成功。
    说明网关抖动会持续**几十秒**量级，12 秒的总预算根本不够。
    改成 8 次、退避 1/2/4/8/15/20/30 秒，总预算约 90 秒，能扛过绝大多数抖动。
    代价是极端情况下一次构建变慢，但这远好于「数据停更」。
    """
    last: Exception | None = None
    for i in range(tries):
        try:
            return dws_run(*args, timeout=timeout)
        except DwsError as e:
            msg = str(e)
            # 冒号后面空无一物 = 子进程崩了，没有可用归因信息。
            # 现在用 DwsError.silent_crash 属性判定，不再从文本里切——
            # 早先 `msg.split("：", 1)[-1].strip()` 的写法一旦消息里补上
            # rc 字样就立刻失效（静默崩溃被当成不可重试，整轮直接废掉）。
            silent_crash = getattr(e, "silent_crash", False) or \
                len(msg.split("：", 1)[-1].strip()) < 8
            transient = silent_crash or any(k in msg for k in (
                "context canceled", "context deadline", "timeout", "timed out",
                "connection reset", "EOF", "502", "503", "504", "internal",
                "socket hang up", "ECONNRESET", "ETIMEDOUT", "EAI_AGAIN"))
            if not transient or i == tries - 1:
                raise
            last = e
            wait = min(30.0, 1.0 * (2 ** i))
            time.sleep(wait)
    raise last  # pragma: no cover


def q_all(table_id: str) -> list[dict]:
    """分页拉全表（接口单页上限 100，超出报 INVALID_LIMIT）。"""
    out: list[dict] = []
    cursor = None
    while True:
        args = ["aitable", "record", "query", "--base-id", BASE,
                "--table-id", table_id, "--page-size", "100"]
        if cursor:
            args += ["--cursor", cursor]
        page = _dws_retry(*args)["data"]
        out.extend(page.get("records") or [])
        cursor = page.get("nextCursor")
        if not cursor or not page.get("records"):
            break
    return out


def text_of(cell) -> str:
    """把各种单元格形态压成干净字符串。"""
    if cell is None:
        return ""
    if isinstance(cell, str):
        return cell.strip()
    if isinstance(cell, (int, float)):
        return str(cell)
    if isinstance(cell, dict):
        if cell.get("value"):
            v = cell["value"]
            return (v[0] if isinstance(v, list) and v else str(v)).strip()
        for k in ("name", "text", "title"):
            if cell.get(k):
                return str(cell[k]).strip()
        return ""
    if isinstance(cell, list):
        return "、".join(text_of(x) for x in cell if text_of(x))
    return str(cell)


def num_of(cell) -> float | None:
    """金额/数字：去掉 ¥ 、千分位，转 float；空返回 None。"""
    s = text_of(cell).replace("¥", "").replace(",", "").replace("￥", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def money(v: float | None) -> str:
    if v is None:
        return "—"
    return f"¥{v:,.2f}"


def day_of(cell) -> str:
    s = text_of(cell)
    return s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else s


def parse_items(raw: str) -> list[dict]:
    """把「维修申报信息」拆成条目列表。"""
    if not raw:
        return []
    items = []
    for block in re.split(r"【第\d+条】", raw):
        block = block.strip()
        if not block:
            continue
        rec: dict[str, str] = {}
        for line in block.splitlines():
            line = line.strip()
            if not line or "：" not in line:
                continue
            k, v = line.split("：", 1)
            rec[k.strip()] = v.strip()
        if rec:
            items.append({
                "name": rec.get("需维修物资名称", ""),
                "level": rec.get("维修紧急程度", ""),
                "qty": rec.get("需维修物资数量", ""),
                "loc": rec.get("需维修物资位置", ""),
                "desc": rec.get("问题描述说明", ""),
                "media": rec.get("问题照片或视频上传", ""),
            })
    return items


def urgency_of(level: str) -> tuple[str, str]:
    """紧急程度 → (标签, 配色类)。"""
    if "已维修" in level:
        return "已自行维修", "gray"
    if "紧急" in level:
        return "紧急", "red"
    if "常规" in level:
        return "常规", "blue"
    return (level[:6] or "未标注"), "gray"


def user_name(uid: str, cache: dict[str, str]) -> str:
    if not uid:
        return ""
    if uid in cache:
        return cache[uid]
    try:
        res = _dws_retry("contact", "user", "get", "--ids", uid, tries=2, timeout=30)
        rows = res.get("result") or []
        name = (rows[0].get("orgEmployeeModel") or {}).get("orgUserName", "") if rows else ""
    except DwsError:
        name = ""
    cache[uid] = name or uid
    return cache[uid]


def uid_of(cell) -> str:
    if isinstance(cell, list) and cell:
        first = cell[0]
        if isinstance(first, dict):
            return str(first.get("userId") or "")
    if isinstance(cell, dict):
        return str(cell.get("userId") or "")
    return ""


# ------------------------------------------------------------------ 组装
def build_dataset(only_unit: str | None = None) -> dict:
    load_media_manifest()
    apps = q_all(T_APP)
    lists = q_all(T_LIST)
    units = q_all(T_UNIT)
    cats = q_all(T_CAT)

    rid2unit = {r["recordId"]: text_of(r["cells"].get("58IefVX")) for r in units}
    # 维修单位表的全集（表内顺序），去重去空。
    # 页面与二维码都以它为准：30 家一个不少，没单的也要有页面。
    all_unit_names: list[str] = []
    for r in units:
        n = rid2unit.get(r["recordId"], "")
        if n and n not in all_unit_names:
            all_unit_names.append(n)
    rid2cat = {}
    for r in cats:
        c = r["cells"]
        rid2cat[r["recordId"]] = (text_of(c.get("ntrwa1J"))
                                  or "-".join(x for x in (text_of(c.get("mpxNFd1")),
                                                          text_of(c.get("k5CU5Z8")),
                                                          text_of(c.get("OGlSARK"))) if x))

    # (审批编号, 单位名) → 清单行
    bills: dict[tuple[str, str], list[dict]] = {}
    for r in lists:
        c = r["cells"]
        no = text_of(c.get(F_L_NO))
        linked = (c.get(F_L_UNIT) or {}).get("linkedRecordIds") or []
        for rid in linked:
            name = rid2unit.get(rid, "")
            if not name or not no:
                continue
            lines = []
            for i in (1, 2, 3):
                m = F_L_LINES[i]
                cat_ids = (c.get(m["cat"]) or {}).get("linkedRecordIds") or []
                cat = rid2cat.get(cat_ids[0], "") if cat_ids else ""
                qty, price = num_of(c.get(m["qty"])), num_of(c.get(m["price"]))
                labor, amount = num_of(c.get(m["labor"])), num_of(c.get(m["amount"]))
                if not any([cat, qty, price, amount]):
                    continue
                lines.append({
                    "cat": cat, "qty": qty, "price": price,
                    "labor": labor, "amount": amount,
                    "loc": text_of(c.get(m["loc"])), "desc": text_of(c.get(m["desc"])),
                })
            bills.setdefault((no, name), []).append({
                "fillTime": text_of(c.get(F_L_FILL_TIME))[:16].replace("T", " "),
                "doneDate": day_of(c.get(F_L_DONE_DATE)),
                "total": num_of(c.get(F_L_TOTAL)),
                "tax": num_of(c.get(F_L_TAX)),
                "remote": num_of(c.get(F_L_REMOTE)),
                "signed": bool(c.get(F_L_SIGN)),
                "lines": lines,
            })

    uname_cache: dict[str, str] = {}
    by_unit: dict[str, list[dict]] = {}
    for r in apps:
        c = r["cells"]
        no = text_of(c.get(F_APP_NO))
        assigned = c.get(F_APP_UNITS) or []
        names = [u.get("name") for u in assigned if isinstance(u, dict) and u.get("name")]
        info_raw = text_of(c.get(F_APP_INFO))
        items = parse_items(info_raw)
        applicant = user_name(uid_of(c.get(F_APP_APPLICANT)), uname_cache)
        for name in names:
            if only_unit and name != only_unit:
                continue
            bl = bills.get((no, name)) or []
            mine = [b for b in bl if b["lines"] or b["total"] is not None]
            done = bool(mine) and any(b["doneDate"] for b in mine)
            by_unit.setdefault(name, []).append({
                "no": no,
                "area": text_of(c.get(F_APP_AREA)),
                "address": text_of(c.get(F_APP_ADDR)),
                "applicant": applicant,
                "phone": text_of(c.get(F_APP_PHONE)),
                "qr": text_of(c.get(F_APP_QRURL)),
                "applyDate": day_of(c.get(F_APP_APPLY_DATE)),
                "dispatchDate": day_of(c.get(F_APP_DISPATCH_DATE)),
                "items": items,
                "status": "done" if done else "pending",
                "bills": mine,
                "media": MEDIA.get(no) or [],
                "total": sum(b["total"] or 0 for b in mine),
                # 维修负责人：按校区名智能匹配（仅国锴装饰页展示，其余单位忽略）
                "owner": owner_of(text_of(c.get(F_APP_AREA))) if name == OWNER_UNIT else "",
            })

    out_units = []
    # **以「维修单位」表为全集**：30 家全部出页面，哪怕当前一单都没有。
    # 早期版本只遍历 by_unit（有单的单位），结果没单的单位没页面、领不到二维码；
    # 而维修单位是相对固定的资源，二维码应当一次发全，不该等它接到第一单才给。
    for name, orders in by_unit.items():
        orders.sort(key=lambda o: (o["status"] == "done", o["dispatchDate"] or o["applyDate"]), reverse=False)
        out_units.append({
            "name": name,
            "orders": orders,
            "stats": {
                "total": len(orders),
                "done": sum(1 for o in orders if o["status"] == "done"),
                "pending": sum(1 for o in orders if o["status"] == "pending"),
                "amount": sum(o["total"] for o in orders),
            },
        })

    seen = {u["name"] for u in out_units}
    for name in all_unit_names:
        if name in seen or (only_unit and name != only_unit):
            continue
        out_units.append({
            "name": name,
            "orders": [],
            "stats": {"total": 0, "done": 0, "pending": 0, "amount": 0.0},
        })

    # 排序：有理赔单的按单量降序在前；零单的按名称排后面（稳定，不跳来跳去）
    out_units.sort(key=lambda u: (u["stats"]["total"] == 0, -u["stats"]["total"], u["name"]))

    # 内容指纹：只有数据真的变了，rev 才变。
    # 用处：serve.py 靠它判断「要不要让扫码的页面自动刷一下」。
    # 若用时间戳判断，表里没新数据也会每 2 分钟刷一次，白白闪烁。
    fingerprint = json.dumps(out_units, ensure_ascii=False, sort_keys=True)
    rev = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:12]

    # 「校区老师签字」是 attachment 字段，钉钉自动化工作流的 FindRecords
    # **读不到附件类型**（编译期直接报 unknown_field_id）。云端要显示这个标记，
    # 只能靠本机把「审批编号 → 是否已签字」写成状态文件，再由云端读回来合并。
    # 不写这个文件的话，云端每 10 分钟重部署一次会把标记抹掉、本机再部署又出现，
    # 页面上的「校区已签字」就会忽隐忽现。
    try:
        signed_state = {}
        for (no, _unit), bl in bills.items():
            if no and any(b["signed"] for b in bl):
                signed_state[no] = True
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "signed.json").write_text(
            json.dumps(signed_state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    except OSError:
        pass

    # 时间一律按北京时间（UTC+8）打印。GitHub Actions 跑在 UTC，
    # 用裸 datetime.now() 会让供应商在手机上看到"数据更新 06:30"（实际 14:30），
    # 以为数据半天没更新。2026-11-06 实际踩到。
    _now = datetime.now(timezone(timedelta(hours=8)))
    return {
        "generated_at": _now.strftime("%Y-%m-%d %H:%M"),
        "built_at": int(time.time()),
        "rev": rev,
        "units": out_units,
    }


# ------------------------------------------------------------------ 页面
def slugify(name: str, idx: int) -> str:
    """单位名 → 稳定 ASCII 文件名（中文不直接进 URL，便于微信/浏览器兼容）。"""
    return f"u{idx:02d}"


def _salt() -> str:
    """令牌盐值：只从环境变量或本地文件读，**绝不写进代码**。

    本文件会进入公开仓库（GitHub Pages 的构建产物源），如果在源码里写死盐值，
    任何人看仓库就能算出全部 30 家单位的页面地址，「令牌不可枚举」直接失效。
    盐值本身不变（换值 = 全部二维码作废），只是搬家。
    """
    s = os.environ.get("PORTAL_SALT", "").strip()
    if s:
        return s
    f = Path(__file__).resolve().parent / "portal_salt.txt"
    if f.exists():
        s = f.read_text(encoding="utf-8").strip()
        if s:
            return s
    raise RuntimeError(
        "缺少令牌盐值：请设置环境变量 PORTAL_SALT，或在脚本同级放 portal_salt.txt。"
    )


def unit_token(name: str) -> str:
    """单位名 → 稳定令牌。

    页面里含校区地址/申请人电话/维修金额，只靠「网址难猜」防护不够；
    文件名带上不可枚举的令牌，单位之间也无法互看（每家只拿到自己那张二维码）。
    """
    salted = f"{_salt()}{name}".encode("utf-8")
    return hashlib.sha256(salted).hexdigest()[:12]


CSS = """<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;padding:0}
body{background:#f2f3f5;color:#1a1d23;font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;padding-bottom:32px}
.hd{background:linear-gradient(135deg,#1f6feb,#3b8bff);color:#fff;padding:20px 18px 18px}
.hd .sub{font-size:12px;opacity:.82;letter-spacing:.3px}
.hd h1{margin:4px 0 0;font-size:22px;font-weight:700;letter-spacing:.5px}
.hd .meta{margin-top:10px;font-size:11.5px;opacity:.78;display:flex;gap:12px;flex-wrap:wrap}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:#e6e8ec;margin:0 0 2px}
.stats div{background:#fff;padding:12px 6px;text-align:center}
.stats b{display:block;font-size:18px;font-weight:700;line-height:1.2}
.stats span{font-size:11px;color:#6b7280}
.b-done b{color:#0a9d5c} .b-pend b{color:#e08300} .b-amt b{color:#1f6feb;font-size:15px}
.wrap{padding:12px}
.tabs{display:flex;gap:8px;margin:0 0 12px}
.tabs button{flex:1;border:1px solid #dcdfe4;background:#fff;color:#4b5563;padding:9px 0;border-radius:9px;font-size:13px;font-weight:600}
.tabs button.on{background:#1f6feb;border-color:#1f6feb;color:#fff}
.card{background:#fff;border-radius:12px;padding:14px;margin-bottom:12px;box-shadow:0 1px 2px rgba(16,24,40,.05)}
.card.done{border-left:3px solid #0a9d5c} .card.pend{border-left:3px solid #e08300}
.row{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px}
.no{font-size:12px;color:#6b7280;font-family:ui-monospace,Menlo,monospace;word-break:break-all}
.pill{font-size:11px;font-weight:700;padding:3px 9px;border-radius:20px;white-space:nowrap}
.pill.done{background:#e6f7ef;color:#0a7d4b} .pill.pend{background:#fff5e5;color:#b46a00}
.pill.red{background:#feecec;color:#c62828} .pill.blue{background:#e8f0fe;color:#1a56db}
.pill.gray{background:#f1f2f4;color:#5f6672}
.loc{font-size:15px;font-weight:700;margin:2px 0 3px}
.addr{font-size:12.5px;color:#5f6672;margin-bottom:10px}
.sec{font-size:12px;color:#8a909c;font-weight:600;margin:12px 0 6px;padding-top:10px;border-top:1px dashed #eceef1}
.it{background:#fafbfc;border-radius:9px;padding:10px 11px;margin-bottom:7px}
.it .n{font-weight:700;font-size:13.5px;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.it .d{font-size:12px;color:#5f6672;margin-top:3px}
.kv{display:flex;justify-content:space-between;font-size:12.5px;padding:3px 0}
.kv span:first-child{color:#6b7280} .kv span:last-child{font-weight:600}
/* ---- 维修负责人（国锴装饰专用）---- */
.kv.owner{margin-top:5px;padding:7px 10px;background:#fff7ed;border:1px solid #fed7aa;border-radius:8px}
.kv.owner span:first-child{color:#9a3412}
.owner-name{color:#c2410c;font-weight:700;font-size:13px}
.own-tabs{display:flex;gap:8px;margin:0 0 12px;flex-wrap:wrap}
.own-tabs button{flex:1 1 auto;min-width:64px;border:1px solid #fed7aa;background:#fff;color:#9a3412;padding:7px 8px;border-radius:9px;font-size:12.5px;font-weight:600;white-space:nowrap}
.own-tabs button.on{background:#c2410c;border-color:#c2410c;color:#fff}
.own-tabs button .tn{opacity:.75;font-size:11px;margin-left:2px}
.money{display:flex;justify-content:space-between;align-items:baseline;background:#f6f9ff;border-radius:9px;padding:11px 12px;margin-top:8px}
.qrs{width:52px;height:52px;border-radius:7px;flex:none;cursor:pointer;display:block}
.qrlink{display:block;margin-top:10px;padding:13px 11px;font-size:13px;color:#0a9d5c;font-weight:600;background:#f2f8f4;border-radius:9px;text-decoration:none}
.qrov{position:fixed;left:0;top:0;right:0;bottom:0;background:rgba(8,12,18,.88);z-index:99;display:none;align-items:center;justify-content:center;flex-direction:column}
.qrov.on{display:flex}
.qrov img{width:min(72vw,300px);height:auto;border-radius:10px;background:#fff;padding:10px;box-sizing:border-box}
.qrov p{color:#e6e8ec;font-size:13.5px;margin-top:14px;line-height:1.7;text-align:center;padding:0 20px}
.money em{font-style:normal;font-size:12px;color:#4b5563}
.money b{font-size:19px;color:#1f6feb;font-weight:700}
.line{font-size:12.5px;padding:7px 0;border-bottom:1px dashed #eceef1;display:flex;justify-content:space-between;gap:10px}
.line:last-child{border-bottom:0}
.line .l{flex:1;min-width:0}
.line .l b{font-weight:600;display:block;font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.line .l i{font-style:normal;color:#8a909c;font-size:11.5px}
.line .r{font-weight:700;color:#1a1d23;white-space:nowrap}
.empty{text-align:center;color:#8a909c;padding:48px 16px;font-size:13px}
.contact{display:flex;gap:8px;margin-top:10px}
.contact a{flex:1;text-align:center;text-decoration:none;padding:9px 0;border-radius:9px;font-size:13px;font-weight:600;background:#f1f5ff;color:#1f6feb}
.ft{text-align:center;color:#9aa0ac;font-size:11px;padding:8px 16px 0}
/* ---- 日期筛选 ---- */
.filter{background:#fff;border-radius:12px;padding:12px;margin-bottom:12px;box-shadow:0 1px 2px rgba(16,24,40,.05)}
.filter .ftitle{display:flex;align-items:center;justify-content:space-between;font-size:12.5px;font-weight:700;color:#374151;margin-bottom:10px}
.filter .ftitle em{font-style:normal;font-weight:600;color:#8a909c;font-size:11.5px}
.chips{display:flex;gap:6px;overflow-x:auto;padding-bottom:2px;margin-bottom:10px;-webkit-overflow-scrolling:touch}
.chips::-webkit-scrollbar{display:none}
.chips button{flex:0 0 auto;border:1px solid #dcdfe4;background:#fff;color:#4b5563;padding:6px 12px;border-radius:16px;font-size:12px;font-weight:600;white-space:nowrap}
.chips button.on{background:#eef4ff;border-color:#1f6feb;color:#1f6feb}
.dfield{display:flex;align-items:center;gap:8px}
.dfield input[type=date]{flex:1;min-width:0;border:1px solid #dcdfe4;border-radius:9px;padding:9px 10px;font-size:13px;color:#1a1d23;background:#fff;-webkit-appearance:none;appearance:none;font-family:inherit}
.dfield .tilde{color:#9aa0ac;font-size:13px;flex:0 0 auto}
.dfield .clr{flex:0 0 auto;border:0;background:#f1f2f4;color:#5f6672;border-radius:9px;padding:9px 12px;font-size:12.5px;font-weight:600}
.sfield{display:flex;align-items:center;gap:8px;margin-top:9px}
.sfield input[type=search]{flex:1;min-width:0;border:1px solid #dcdfe4;border-radius:9px;padding:9px 10px;font-size:13px;color:#1a1d23;background:#fff;-webkit-appearance:none;appearance:none;font-family:inherit}
.sfield input[type=search]::placeholder{color:#a6adb8}
.sfield .clr{flex:0 0 auto;border:0;background:#f1f2f4;color:#5f6672;border-radius:9px;padding:9px 12px;font-size:12.5px;font-weight:600}
.dhint{margin-top:9px;font-size:12px;color:#6b7280;line-height:1.6}
.dhint b{color:#1f6feb}
.rst{margin-top:10px;padding-top:10px;border-top:1px dashed #eceef1;display:flex;justify-content:space-between;font-size:12.5px}
.rst span{color:#6b7280} .rst b{color:#1a1d23}
@media (prefers-color-scheme:dark){
 body{background:#111418;color:#e6e8ec}
 .stats{background:#262b33} .stats div{background:#1a1e24}
 .card{background:#1a1e24;box-shadow:none} .it{background:#21262e}
 .addr,.kv span:first-child,.it .d{color:#9aa2ae}
 .money{background:#1c2530} .line{border-color:#2a3038} .qrlink{background:#1b2a22;color:#3ecf8e}
 .tabs button{background:#1a1e24;border-color:#2a3038;color:#b6bdc9}
 .ft{color:#6b7280}
 .filter{background:#1a1e24;box-shadow:none}
 .filter .ftitle{color:#c9d0da}
 .chips button{background:#21262e;border-color:#2a3038;color:#b6bdc9}
 .chips button.on{background:#1c2f4d;border-color:#3b8bff;color:#8fb8ff}
 .kv.owner{background:#2a231c;border-color:#5c3a22} .kv.owner span:first-child{color:#e7a875} .owner-name{color:#fbbf24}
 .own-tabs button{background:#21262e;border-color:#5c3a22;color:#e7a875}
 .own-tabs button.on{background:#c2410c;border-color:#c2410c;color:#fff}
 .dfield input[type=date]{background:#21262e;border-color:#2a3038;color:#e6e8ec;color-scheme:dark}
 .dfield .clr{background:#2a3038;color:#b6bdc9}
 .sfield input[type=search]{background:#21262e;border-color:#2a3038;color:#e6e8ec;color-scheme:dark}
 .sfield .clr{background:#2a3038;color:#b6bdc9}
 .rst{border-color:#2a3038} .rst b{color:#e6e8ec}
 .fwd{background:#1c2f4d;color:#8fb8ff} .arr button{background:#21262e;border-color:#2a3038;color:#b6bdc9} .arr .arr-btn{background:#1c2f4d;border-color:#3b8bff;color:#8fb8ff} .arr-badge{background:#1b2a22;color:#3ecf8e} .arr input[type=date]{background:#21262e;border-color:#2a3038;color:#e6e8ec;color-scheme:dark} .thb{background:#21262e}

}

/* ---- 报修图片/视频 ---- */
.thumbs{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:6px}
.thb{position:relative;border:0;padding:0;background:#f1f2f4;border-radius:8px;overflow:hidden;aspect-ratio:1;cursor:pointer;font:inherit}
.thb img{width:100%;height:100%;object-fit:cover;display:block}
.thb.vid span{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:26px;color:#fff;background:rgba(0,0,0,.35)}
.thb i{position:absolute;left:4px;right:4px;bottom:3px;font-style:normal;font-size:9px;color:#fff;text-shadow:0 1px 2px rgba(0,0,0,.8);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:left}
.mvov img,.mvov video{max-width:min(92vw,560px);max-height:70vh;border-radius:10px;display:block}
.mvov img{background:#fff}
.mvov video{background:#000}
.mvov p{color:#e6e8ec;font-size:13px;margin-top:12px;line-height:1.7;text-align:center;padding:0 20px}
.ov-x{position:absolute;top:14px;right:14px;width:36px;height:36px;border-radius:50%;border:0;background:rgba(255,255,255,.18);color:#fff;font-size:17px;cursor:pointer}
/* ---- 每单操作行：转发 + 已安排 ---- */
.ops{display:flex;gap:8px;align-items:flex-start;margin-top:12px;flex-wrap:wrap}
.fwd{display:inline-block;padding:9px 14px;border-radius:9px;background:#f1f5ff;color:#1f6feb;font-size:13px;font-weight:600;text-decoration:none;cursor:pointer}
.arr{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px;flex:1;min-width:180px}
.arr-badge{background:#e6f7ef;color:#0a7d4b;font-weight:700;padding:6px 10px;border-radius:9px}
.arr button{border:1px solid #dcdfe4;background:#fff;color:#374151;padding:8px 12px;border-radius:9px;font-size:12.5px;font-weight:600;cursor:pointer}
.arr .arr-btn{background:#eef4ff;border-color:#1f6feb;color:#1f6feb}
.arr .arr-form{display:flex;gap:6px;align-items:center}
.arr input[type=date]{border:1px solid #dcdfe4;border-radius:9px;padding:7px 9px;font-size:12.5px;color:#1a1d23;-webkit-appearance:none;appearance:none;font-family:inherit}
.overdue{display:none}
/* ---- 提示条 ---- */
.toast{position:fixed;left:50%;bottom:12%;transform:translateX(-50%) translateY(20px);background:rgba(20,26,34,.92);color:#fff;font-size:13px;padding:10px 16px;border-radius:20px;opacity:0;pointer-events:none;transition:.25s;z-index:120;max-width:80vw;text-align:center}
.toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
</style>"""

OPS = """<div class="ops">
  <a class="fwd" data-href="o-{no}.html">转发给师傅</a>
  <div class="arr" data-no="{no}">
    <span class="arr-badge" style="display:none">已安排 · <b class="arr-date"></b></span>
    <button type="button" class="arr-btn">已安排师傅</button>
    <button type="button" class="arr-undo" style="display:none">撤销安排</button>
    <span class="arr-form" style="display:none"><input type="date" class="arr-when" aria-label="预计上门日期"><button type="button" class="arr-save">保存</button><button type="button" class="arr-cancel">取消</button></span>
  </div>
</div>"""
OVERLAYS = """<div id="qrOv" class="qrov"><button type="button" class="ov-x">✕</button><img id="qrOvImg" alt="填报二维码"/><p>维修完成后扫码填报维修服务单<br/>长按可识别二维码，或保存图片</p></div>
<div id="mvOv" class="qrov mvov"><button type="button" class="ov-x">✕</button><div id="mvBox"></div></div>
<div id="toast" class="toast"></div>
<iframe id="mksIf" title="marks" style="position:absolute;width:0;height:0;border:0" src="https://jkwx-repair-portal.app.workbuddy.host/bridge.html?sharecode=NUM5RPANLE"></iframe>
<script>
(function(){
  var BD='https://jkwx-repair-portal.app.workbuddy.host';
  var QROV=document.getElementById('qrOv'),QRIMG=document.getElementById('qrOvImg');
  var MVOV=document.getElementById('mvOv'),MVBOX=document.getElementById('mvBox');
  var TOAST=document.getElementById('toast'),IFR=document.getElementById('mksIf');
  var cards=[].slice.call(document.querySelectorAll('.card'));
  var MARKS={},REQ=0,PEND={},bridgeUp=false,tries=0;
  function pad(n){return n<10?'0'+n:''+n}
  function fmt(d){return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())}
  function today(){var d=new Date();d.setHours(0,0,0,0);return d}
  function esc(s){return String(s).replace(/[&<>"']/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  var toastT=null;
  function toast(s){TOAST.textContent=s;TOAST.classList.add('on');clearTimeout(toastT);toastT=setTimeout(function(){TOAST.classList.remove('on')},2600)}
  function copyText(s){
    function legacy(){var ta=document.createElement('textarea');ta.value=s;ta.style.cssText='position:fixed;left:-999px;top:0';document.body.appendChild(ta);ta.select();var ok=false;try{ok=document.execCommand('copy')}catch(e){}document.body.removeChild(ta);return ok}
    if(navigator.clipboard&&navigator.clipboard.writeText){try{return navigator.clipboard.writeText(s).then(function(){return true},function(){return legacy()})}catch(e){}}
    return Promise.resolve(legacy());
  }
  // ---- 报修图片/视频放大查看 ----
  function openMedia(th){
    var src=th.getAttribute('data-src'),name=th.getAttribute('data-name')||'',vid=th.getAttribute('data-video')==='1';
    if(vid){MVBOX.innerHTML='<video src="'+esc(src)+'" controls playsinline webkit-playsinline preload="metadata"></video><p>'+(name?esc(name)+'<br/>':'')+'点右上角 ⋯ 菜单可保存视频</p>'}
    else{MVBOX.innerHTML='<img src="'+esc(src)+'" alt="报修图片"/><p>'+(name?esc(name)+'<br/>':'')+'长按图片可识别或保存</p>'}
    MVOV.classList.add('on');
  }
  document.addEventListener('click',function(e){
    var t=e.target;
    var q=t.closest?t.closest('.qrs'):null;
    if(q){QRIMG.src=q.getAttribute('src');QROV.classList.add('on');return}
    var th=t.closest?t.closest('.thb'):null;
    if(th){openMedia(th);return}
    if(t.closest&&t.closest('.ov-x')){QROV.classList.remove('on');MVOV.classList.remove('on');return}
    if(t===QROV)QROV.classList.remove('on');
    if(t===MVOV||(t.closest&&t.closest('#mvOv p')))MVOV.classList.remove('on');
  },true);
  // ---- 已安排标记（经 bridge iframe 写云数据库，所有打开本页的人可见） ----
  window.addEventListener('message',function(ev){
    if(ev.origin!==BD)return;
    var d=ev.data||{};
    if(d.type==='bridge-ready'){bridgeUp=true;loadMarks()}
    else if(PEND[d.req]&&(d.type==='marks-data'||d.type==='marks-set-done')){var f=PEND[d.req];delete PEND[d.req];f(d)}
  });
  function bridgeCall(msg){return new Promise(function(res){
    if(!IFR.contentWindow)return res(null);
    var req=++REQ;msg.req=req;PEND[req]=res;
    try{IFR.contentWindow.postMessage(msg,'*')}catch(e){return res(null)}
    setTimeout(function(){if(PEND[req]){delete PEND[req];res(null)}},10000);
  })}
  function loadMarks(){bridgeCall({type:'marks-get'}).then(function(r){
    if(!r){tries++;if(tries<4)setTimeout(loadMarks,3500);return}
    if(r.error)return;
    MARKS={};(r.data||[]).forEach(function(m){MARKS[m.order_no]=m});
    renderMarks();overdueCheck();
  })}
  function renderMarks(){
    cards.forEach(function(c){
      var no=c.getAttribute('data-no');if(!no)return;
      var box=c.querySelector('.arr');if(!box)return;
      var m=MARKS[no],on=!!(m&&m.arranged);
      box.querySelector('.arr-badge').style.display=on?'':'none';
      if(on)box.querySelector('.arr-date').textContent=(m.visit_date||'已定');
      box.querySelector('.arr-btn').style.display=on?'none':'';
      box.querySelector('.arr-undo').style.display=on?'':'none';
      box.querySelector('.arr-form').style.display='none';
    });
  }
  function setStatus(no,arranged,date,box){
    var btns=[].slice.call(box.querySelectorAll('button'));btns.forEach(function(b){b.disabled=true});
    bridgeCall({type:'marks-set',order_no:no,arranged:arranged,visit_date:date}).then(function(r){
      btns.forEach(function(b){b.disabled=false});
      if(!r){toast('标记服务未就绪，请稍后再试');return}
      if(r.error){toast('保存失败：'+r.error);return}
      MARKS[no]={order_no:no,arranged:arranged,visit_date:date||null};
      renderMarks();overdueCheck();
      toast(arranged?'已标记：已安排师傅':'已撤销标记');
    });
  }
  document.addEventListener('click',function(e){
    var box=e.target.closest?e.target.closest('.arr'):null;if(!box)return;
    var no=box.getAttribute('data-no'),f=box.querySelector('.arr-form'),inp=box.querySelector('.arr-when');
    if(e.target.classList.contains('arr-btn')){
      f.style.display='';
      if(!inp.value){var d=today();d.setDate(d.getDate()+1);inp.value=fmt(d)}
    }else if(e.target.classList.contains('arr-cancel')){f.style.display='none'}
    else if(e.target.classList.contains('arr-save')){
      var v=inp.value;if(!v){toast('请选择预计上门日期');return}
      setStatus(no,true,v,box);
    }else if(e.target.classList.contains('arr-undo')){setStatus(no,false,'',box)}
  });
  // ---- 超时：待维修且未安排，超派单时间 5 天 ----
  function overdueCheck(){
    var lim=today();lim.setDate(lim.getDate()-5);
    cards.forEach(function(c){
      var no=c.getAttribute('data-no'),s=c.getAttribute('data-s'),day=c.getAttribute('data-d')||'';
      var m=MARKS[no];
      var bad=s==='pending'&&!(m&&m.arranged)&&day&&new Date(day+'T00:00:00')<lim;
      var b=c.querySelector('.overdue');
      if(b)b.style.display=bad?'':'none';
    });
  }
  // ---- 转发：复制本单独立页链接 ----
  document.addEventListener('click',function(e){
    var f=e.target.closest?e.target.closest('.fwd'):null;if(!f)return;
    var href=f.getAttribute('data-href');
    var url=location.origin+location.pathname.replace(/[^\\/]*$/,'')+href;
    copyText(url).then(function(ok){toast(ok?'链接已复制，去微信粘贴发给师傅':'复制失败，请长按页面地址手动复制')});
  });
  overdueCheck();
})();
</script>
"""
ORDER_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#f5f6f8">
<meta name="rev" content="{rev}">
<title>{no} · 维修单详情</title>
{css}
</head>
<body>
<div class="hd">
  <div class="sub">维修申报 · 单据详情（转发页）</div>
  <h1 style="font-size:17px;word-break:break-all">{no}</h1>
  <div class="meta"><span>{unit}</span><span>派单 {dispatchDate}</span><span>金额 {amount}</span></div>
</div>
<div class="wrap">
  <div class="card {status}" data-no="{no}" data-s="{status}" data-d="{dateKey}">
    <div class="row">
      <div class="no">{no}</div>
      <div style="display:flex;align-items:center;gap:8px;flex:none">{qrsmall}
      <span class="pill red overdue">⚠ 超时</span>
      <div class="pill {status}">{statusText}</div></div>
    </div>
    <div class="loc">{loc}</div>
    <div class="addr">{address}</div>
    <div class="kv"><span>申请人 / 电话</span><span>{applicant} {phone}</span></div>
    <div class="kv"><span>派单时间</span><span>{dispatchDate}</span></div>
    {items}
    {bills}
    {media}
    {ops}
  </div>
</div>
<div class="ft">数据来自钉钉 AI 表格「维修申报」，如与现场不符请联系总部资产管理部</div>
<script>
(function(){{
  // 转发页也自动探新：数据一变整页刷新，师傅看到的永远是最新内容
  var MYREV=document.querySelector('meta[name=rev]').content||'';
  if(typeof fetch!=='function')return;
  // 带版本号重载：Pages 的 HTML 带 max-age=600，直接 reload 会拿到旧缓存，
  // 只有换 URL（加 ?v=rev）才能保证取到刚部署的新页面。
  function hardReload(rev){{
    try{{
      var u=new URL(location.href);u.searchParams.set('v',rev||String(Date.now()));
      location.replace(u.toString());
    }}catch(e){{location.reload()}}
  }}
  function probe(){{
    if(document.hidden)return;
    fetch('data/rev.json?ts='+Date.now(),{{cache:'no-store'}})
      .then(function(r){{return r.ok?r.json():null}})
      .then(function(j){{if(j&&j.rev&&j.rev!==MYREV)hardReload(j.rev)}})
      .catch(function(){{}});
  }}
  document.addEventListener('visibilitychange',function(){{if(!document.hidden)probe()}});
  setInterval(probe,45000);
  // 进页面立刻校验一次：缓存里拿到的旧页面能马上发现并换新
  probe();
}})();
</script>
{overlays}
</body>
</html>"""

# ---------------- 媒体（报修图片/视频） ----------------
# repair-qr-dispatch 出单时把该单附件上传到仓库 media/<单号>/ 并维护
# media/manifest.json。Actions 里检出仓库后按 cwd 读取；本机模式没有
# 该文件 → 空表，页面自然不显示图片块。
MEDIA: dict[str, list[dict]] = {}
MEDIA_ROOT: Path | None = None


def load_media_manifest() -> None:
    global MEDIA_ROOT
    if MEDIA:
        return
    for base in (Path.cwd(), ROOT):
        p = base / "media" / "manifest.json"
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                MEDIA.update(data)
                MEDIA_ROOT = base / "media"
                return
        except (OSError, ValueError):
            continue


def copy_media() -> None:
    """把仓库里的 media/ 摊进 site/，随 artifact 一起发布。"""
    if not MEDIA_ROOT or not MEDIA_ROOT.exists():
        return
    tgt = SITE / "media"
    if tgt.exists():
        shutil.rmtree(tgt)
    shutil.copytree(MEDIA_ROOT, tgt)


def media_section(order: dict) -> str:
    ms = order.get("media") or []
    no = (order.get("no") or "").strip()
    if not ms or not no:
        return ""
    thumbs = []
    for m in ms:
        fname = str(m.get("file") or "")
        if not fname:
            continue
        src = f"media/{urlquote(no, safe='')}/{urlquote(fname, safe='')}"
        # 宫格优先用小缩略图（秒开），没有 thumb 字段的旧数据回退原图
        tname = str(m.get("thumb") or fname)
        tsrc = f"media/{urlquote(no, safe='')}/{urlquote(tname, safe='')}"
        name = str(m.get("name") or fname)
        nesc = html.escape(name, quote=True)
        if m.get("video"):
            thumbs.append(
                f'<button type="button" class="thb vid" data-src="{src}" '
                f'data-video="1" data-name="{nesc}"><span>▶</span>'
                f'<i>{html.escape(name)}</i></button>')
        else:
            thumbs.append(
                f'<button type="button" class="thb" data-src="{src}" '
                f'data-name="{nesc}"><img src="{tsrc}" loading="lazy" '
                f'alt="报修图片"/></button>')
    if not thumbs:
        return ""
    return (f'<div class="sec">报修图片/视频（{len(thumbs)}）点击查看大图</div>'
            f'<div class="thumbs">{"".join(thumbs)}</div>')


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#f5f6f8">
<meta name="rev" content="{rev}">
<title>{unit} · 我的维修单</title>
{css}
</head>
<body>
<div class="hd">
  <div class="sub">维修申报 · 分派单查询</div>
  <h1>{unit}</h1>
  <div class="meta"><span id="upd">数据更新 {generated_at}</span><span id="chk"></span><span>共 {total} 单</span></div>
</div>
<div class="stats">
  <div><b id="s-total">{total}</b><span>分派单数</span></div>
  <div class="b-done"><b id="s-done">{done}</b><span>已维修</span></div>
  <div class="b-pend"><b id="s-pend">{pending}</b><span>待维修</span></div>
  <div class="b-amt"><b id="s-amt">{amount}</b><span>累计金额</span></div>
</div>
<div class="wrap">
  <div class="filter">
    <div class="ftitle">按派单时间筛选 <em>申请单·派单时间</em></div>
    <div class="chips" id="chips">
      <button data-q="all" class="on">全部</button>
      <button data-q="7">近7天</button>
      <button data-q="30">近30天</button>
      <button data-q="tm">本月</button>
      <button data-q="lm">上月</button>
      <button data-q="ty">今年</button>
    </div>
    <div class="sfield">
      <input type="search" id="kw" placeholder="搜索校区关键字，如：电子路 / 新教师学院" autocomplete="off">
      <button class="clr" id="kw-clr" style="visibility:hidden">重置</button>
    </div>
    <div class="dfield">
      <input type="date" id="d-from" aria-label="开始日期">
      <span class="tilde">至</span>
      <input type="date" id="d-to" aria-label="结束日期">
      <button class="clr" id="d-reset">重置</button>
    </div>
    <div class="dhint" id="dhint"></div>
    <div class="rst">
      <span>筛选结果</span>
      <b id="rst-txt">—</b>
    </div>
  </div>

  <div class="tabs">
    <button class="on" data-f="all">全部 <span class="tn">{total}</span></button>
    <button data-f="pending">待维修 <span class="tn">{pending}</span></button>
    <button data-f="done">已维修 <span class="tn">{done}</span></button>
  </div>
  {owner_tabs}
  <div id="list">{cards}</div>
  <div id="empty" class="empty" style="display:none"><span id="empty-title">该条件下暂无单据</span><div id="empty-sub" style="margin-top:8px;font-size:12px;color:#9aa0ac"></div></div>
</div>
<div class="ft">数据来自钉钉 AI 表格「维修申报」，如与现场不符请联系总部资产管理部</div>
<script>
(function(){{
  var cards=[].slice.call(document.querySelectorAll('.card'));
  var fromEl=document.getElementById('d-from'),toEl=document.getElementById('d-to');
  var chips=[].slice.call(document.querySelectorAll('#chips button'));
  var tabs=[].slice.call(document.querySelectorAll('.tabs button'));
  var ownTabs=[].slice.call(document.querySelectorAll('#own-tabs button'));
  var state={{q:'all',f:'all',from:'',to:'',kw:'',owner:'all'}};

  // 本单位实际派单日期范围（用于空结果时给出可选项，避免误判"页面坏了"）
  // 每单校区名缓存（.loc 即钉钉「校区」全串，如 川渝事业部-…-新都电子路中心校）
  cards.forEach(function(c){{var L=c.querySelector('.loc');c.dataset.area=L?L.textContent.toLowerCase():''}});
  var days=cards.map(function(c){{return c.dataset.d}}).filter(Boolean).sort();
  var dmin=days[0]||'', dmax=days[days.length-1]||'';
  if(dmin){{
    fromEl.min=dmin;toEl.min=dmin;fromEl.max=dmax;toEl.max=dmax;
  }}

  function pad(n){{return n<10?'0'+n:''+n}}
  function fmt(d){{return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())}}
  function today(){{var d=new Date();d.setHours(0,0,0,0);return d}}
  function shift(n){{var d=today();d.setDate(d.getDate()+n);return d}}

  function rangeOf(q){{
    var t=today(),y=t.getFullYear(),m=t.getMonth();
    if(q==='7')  return [fmt(shift(-6)),fmt(t)];
    if(q==='30') return [fmt(shift(-29)),fmt(t)];
    if(q==='tm') return [fmt(new Date(y,m,1)),fmt(t)];
    if(q==='lm') return [fmt(new Date(y,m-1,1)),fmt(new Date(y,m,0))];
    if(q==='ty') return [fmt(new Date(y,0,1)),fmt(t)];
    return ['',''];
  }}

  function apply(){{
    var lo=state.from,hi=state.to,n=0,sum=0,p=0,d=0;
    cards.forEach(function(c){{
      var day=c.dataset.d||'';
      var okDate=(!lo||(day&&day>=lo))&&(!hi||(day&&day<=hi));
      var okTab=(state.f==='all'||c.dataset.s===state.f);
      var okKw=!state.kw||((c.dataset.area||'').indexOf(state.kw)>=0);
      var okOwner=state.owner==='all'||(c.dataset.owner||'')===state.owner;
      var show=okDate&&okTab&&okKw&&okOwner;
      c.style.display=show?'':'none';
      if(show){{n++;sum+=parseFloat(c.dataset.amt||0);
        if(c.dataset.s==='done')d++;else p++;}}
    }});
    document.getElementById('empty').style.display=n?'none':'block';

    document.getElementById('s-total').textContent=n;
    document.getElementById('s-done').textContent=d;
    document.getElementById('s-pend').textContent=p;
    document.getElementById('s-amt').textContent='¥'+sum.toLocaleString('zh-CN',
      {{minimumFractionDigits:2,maximumFractionDigits:2}});

    tabs[0].querySelector('.tn').textContent=n;
    tabs[1].querySelector('.tn').textContent=p;
    tabs[2].querySelector('.tn').textContent=d;

    var parts=[];
    if(state.kw)parts.push('校区含「'+state.kw+'」');
    if(lo||hi)parts.push((lo||'最早')+' 至 '+(hi||'今天'));
    if(state.owner!=='all')parts.push('负责人 '+state.owner);
    parts.push(state.f==='pending'?'待维修':state.f==='done'?'已维修':'全部状态');
    document.getElementById('dhint').innerHTML=parts.join(' · ')+
      '　→　命中 <b>'+n+'</b> 单';

    var sub=document.getElementById('empty-sub');
    var et=document.getElementById('empty-title');
    if(n===0&&dmin){{
      var scope=(lo||hi)?'该时间段内':'';
      sub.textContent=scope+'本单位派单日期范围：'+dmin+' 至 '+dmax+
        (state.f!=='all'?'（当前只看'+(state.f==='pending'?'待维修':'已维修')+'）':'');
      if(et)et.textContent='该条件下暂无单据';
    }}else if(n===0&&!dmin){{
      // 这家单位一单都没接到过：不要说「该条件下」，会让人以为是自己筛没了
      if(et)et.textContent='暂无分派给本单位的维修单';
      sub.textContent='总部有单派过来后，本页会自动更新';
    }}else{{sub.textContent='';}}
  }}

  chips.forEach(function(b){{
    b.onclick=function(){{
      chips.forEach(function(x){{x.classList.remove('on')}});b.classList.add('on');
      state.q=b.dataset.q;
      var r=rangeOf(state.q);
      state.from=r[0];state.to=r[1];
      fromEl.value=r[0];toEl.value=r[1];
      apply();
    }};
  }});

  function manual(){{
    state.from=fromEl.value;state.to=toEl.value;
    chips.forEach(function(x){{x.classList.remove('on')}});
    apply();
  }}
  fromEl.onchange=manual; toEl.onchange=manual;

  document.getElementById('d-reset').onclick=function(){{
    state.from='';state.to='';fromEl.value='';toEl.value='';
    chips.forEach(function(x){{x.classList.remove('on')}});
    chips[0].classList.add('on');state.q='all';
    apply();
  }};

  // 校区关键字搜索：与时间/状态筛选叠加生效
  var kwEl=document.getElementById('kw'),kwClr=document.getElementById('kw-clr');
  kwEl.oninput=function(){{
    state.kw=kwEl.value.trim().toLowerCase();
    kwClr.style.visibility=state.kw?'visible':'hidden';
    apply();
  }};
  kwClr.onclick=function(){{
    kwEl.value='';state.kw='';kwClr.style.visibility='hidden';apply();kwEl.focus();
  }};

  tabs.forEach(function(b){{
    b.onclick=function(){{
      tabs.forEach(function(x){{x.classList.remove('on')}});b.classList.add('on');
      state.f=b.dataset.f;apply();
    }};
  }});

  // 维修负责人筛选（仅国锴装饰页有 ownTabs 按钮）
  ownTabs.forEach(function(b){{
    b.onclick=function(){{
      ownTabs.forEach(function(x){{x.classList.remove('on')}});b.classList.add('on');
      state.owner=b.dataset.o||'all';apply();
    }};
  }});

  apply();

  // ---- 实时性：后台数据一变就自动换页 ----
  // 页面本身是静态文件（秒开、可缓存），实时靠这里主动探版本。
  // rev 变了 → 整页刷新（数据真变了）；rev 没变但构建时间变了 → 只原地
  // 更新「数据更新 HH:MM」文字，不闪屏。2026-11-09 修正：只比 rev 会让
  // 供应商在数据没变时一直看到旧时间，误以为系统停更（实际已反复踩坑）。
  var MYREV=document.querySelector('meta[name=rev]').content||'';
  var UPDEL=document.getElementById('upd');
  var MYTIME=UPDEL?UPDEL.textContent.replace(/^数据更新\\s*/,''):'';
  var probing=false;
  // 带版本号重载：HTML 有 max-age=600，直接 reload 可能拿到旧缓存页，
  // 表现为「数据早已更新、手机上时间戳不动」。换 URL 才是一次真取新。
  function hardReload(rev){{
    try{{
      var u=new URL(location.href);u.searchParams.set('v',rev||String(Date.now()));
      location.replace(u.toString());
    }}catch(e){{location.reload()}}
  }}
  function probe(){{
    if(probing||document.hidden)return;
    // 极老的微信内核没有 fetch：直接放弃探测，页面照常显示（只是不自动刷新）
    if(typeof fetch!=='function')return;
    probing=true;
    fetch('data/rev.json?ts='+Date.now(),{{cache:'no-store'}})
      .then(function(r){{return r.ok?r.json():null}})
      .then(function(j){{
        if(!j||!j.rev)return;
        var C=document.getElementById('chk');
        if(C){{C.textContent='已校验 '+new Date().toLocaleTimeString('zh-CN',
          {{hour:'2-digit',minute:'2-digit'}})}};
        if(j.rev===MYREV){{
          // 数据没变，只是重新构建过：把时间戳文字换新即可
          var t=j.generated_at;
          if(t&&MYTIME&&t!==MYTIME){{
            MYTIME=t;
            if(UPDEL)UPDEL.textContent='数据更新 '+t;
          }}
          return;
        }}
        // 数据变了：保留用户当前的筛选条件，只把内容换掉
        var keepF=state.f, keepQ=state.q, keepFrom=state.from, keepTo=state.to, keepOwner=state.owner;
        try{{sessionStorage.setItem('jkwx-f',JSON.stringify(
          {{f:keepF,q:keepQ,from:keepFrom,to:keepTo,owner:keepOwner}}))}}catch(e){{}}
        hardReload(j.rev);
      }})
      .catch(function(){{}})
      .then(function(){{probing=false}});
  }}
  // 回到前台立刻探一次（微信里切回来最需要新数据），在页时每 45s 探一次
  document.addEventListener('visibilitychange',function(){{if(!document.hidden)probe()}});
  setInterval(probe,45000);
  // 进页面立刻校验一次：缓存里拿到的旧页面能马上发现并换新
  probe();

  // 从上次刷新恢复筛选条件
  try{{
    var saved=JSON.parse(sessionStorage.getItem('jkwx-f')||'null');
    if(saved){{
      sessionStorage.removeItem('jkwx-f');
      if(saved.q&&saved.q!=='all'){{
        var cb=chips.filter(function(x){{return x.dataset.q===saved.q}})[0];
        if(cb){{chips.forEach(function(x){{x.classList.remove('on')}});cb.classList.add('on')}}
      }}
      if(saved.from||saved.to){{
        fromEl.value=saved.from||'';toEl.value=saved.to||'';
        state.from=saved.from||'';state.to=saved.to||'';
      }}
      if(saved.f&&saved.f!=='all'){{
        var tb=tabs.filter(function(x){{return x.dataset.f===saved.f}})[0];
        if(tb){{tabs.forEach(function(x){{x.classList.remove('on')}});tb.classList.add('on')}}
        state.f=saved.f;
      }}
      if(saved.owner&&saved.owner!=='all'){{
        var ob=ownTabs.filter(function(x){{return x.dataset.o===saved.owner}})[0];
        if(ob){{ownTabs.forEach(function(x){{x.classList.remove('on')}});ob.classList.add('on')}}
        state.owner=saved.owner;
      }}
      apply();
    }}
  }}catch(e){{}}
}})();
</script>
{overlays}
</body>
</html>"""


CARD = """<div class="card {status}" data-no="{no}" data-s="{status}" data-d="{dateKey}" data-amt="{amtRaw}" data-owner="{owner}">
  <div class="row">
    <div class="no">{no}</div>
    <div style="display:flex;align-items:center;gap:8px;flex:none">{qrsmall}
    <span class="pill red overdue">⚠ 超时</span>
    <div class="pill {status}">{statusText}</div></div>
  </div>
  <div class="loc">{loc}</div>
  <div class="addr">{address}</div>
  <div class="kv"><span>申请人 / 电话</span><span>{applicant} {phone}</span></div>
  <div class="kv"><span>派单时间</span><span>{dispatchDate}</span></div>
  {owner_kv}
  {items}
  {bills}
  {media}
  {ops}
</div>"""


def qr_data_uri(text: str) -> str:
    """把填报链接渲染成 PNG data URI（构建期内嵌，页面零外部依赖）。

    与 repair-qr-dispatch 的 qr.py 同口径：纠错 M → 超容自动降 L。
    环境没有 qrcode 库时返回空串，页面退化为纯链接按钮，不阻断构建。
    """
    if not text:
        return ""
    try:
        import qrcode  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return ""
    import qrcode.constants  # noqa: PLC0415
    for ecc in (qrcode.constants.ERROR_CORRECT_M, qrcode.constants.ERROR_CORRECT_L):
        try:
            img = qrcode.make(text, error_correction=ecc, border=2, box_size=4)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        except Exception:  # noqa: BLE001
            continue
    return ""


def qr_block(order: dict) -> str:
    """每单右上角的小二维码：点击放大成大图（可保存/长按识别），不直接跳转表单。"""
    url = order.get("qr") or ""
    if not url:
        return ""
    uri = qr_data_uri(url)
    if uri:
        return '<img class="qrs" src="' + uri + '" alt="填报二维码"/>'
    esc = html.escape(url, quote=True)
    return ('<a class="qrlink" href="' + esc + '">'
            '维修完成后<b>点击此处</b>填报维修服务单</a>')


def order_items_bills(o: dict) -> tuple[str, str]:
    """渲染一单的维修项 + 维修清单（单位页卡片与转发页共用）。"""
    items_html = []
    for it in o["items"]:
        label, cls = urgency_of(it["level"])
        bits = []
        if it["qty"]:
            bits.append(f'数量 {it["qty"]}')
        if it["loc"]:
            bits.append(f'位置 {it["loc"]}')
        if it["desc"]:
            bits.append(it["desc"])
        items_html.append(
            f'<div class="it"><div class="n">{it["name"] or "未命名"}'
            f'<span class="pill {cls}">{label}</span></div>'
            f'<div class="d">{" · ".join(bits) or "—"}</div></div>')

    bill_html = ""
    if o["bills"]:
        parts = []
        for b in o["bills"]:
            rows = "".join(
                f'<div class="line"><div class="l"><b>{ln["cat"] or "维修项"}</b>'
                f'<i>{"数量 " + (str(int(ln["qty"])) if ln["qty"] is not None else "—")}'
                f' × 单价 {money(ln["price"])}'
                f'{" · 人工费 " + money(ln["labor"]) if ln["labor"] else ""}'
                f'{" · " + ln["desc"] if ln["desc"] else ""}</i></div>'
                f'<div class="r">{money(ln["amount"])}</div></div>'
                for ln in b["lines"]) or '<div class="line"><div class="l">未填明细</div></div>'
            extra = []
            if b["tax"]:
                extra.append(f"税费 {money(b['tax'])}")
            if b["remote"]:
                extra.append(f"远程费 {money(b['remote'])}")
            parts.append(
                f'<div class="sec">维修清单 · 填报 {b["fillTime"] or "—"}'
                f'{" · 完成 " + b["doneDate"] if b["doneDate"] else ""}'
                f'{" · 校区已签字" if b["signed"] else ""}</div>{rows}'
                f'<div class="money"><em>{" · ".join(extra) or "含税总额"}</em>'
                f'<b>{money(b["total"])}</b></div>')
        bill_html = "".join(parts)
    else:
        bill_html = ('<div class="sec">维修清单</div>'
                     '<div class="it"><div class="d">该单尚未收到维修清单报单，'
                     '请完成维修后扫码填报维修服务单</div></div>')
    return "".join(items_html), bill_html


def write_order_pages(ds: dict) -> set[str]:
    """每张申请单 → site/o-<审批编号>.html（独立转发页）。

    收件师傅拿到链接即可看全部内容、放大二维码、看报修图片、标记已安排。
    审批编号是长数字不可枚举；同一编号派多家单位时显示第一家名。
    """
    seen: dict[str, tuple[str, dict]] = {}
    for u in ds["units"]:
        for o in u["orders"]:
            no = (o.get("no") or "").strip()
            if no and no not in seen:
                seen[no] = (u["name"], o)
    for no, (uname, o) in seen.items():
        items_html, bill_html = order_items_bills(o)
        st = o["status"]
        html_txt = ORDER_PAGE.format(
            rev=ds["rev"],
            generated_at=ds["generated_at"],
            css=CSS,
            overlays=OVERLAYS,
            unit=uname,
            no=no,
            status=st,
            statusText="已维修" if st == "done" else "待维修",
            loc=o["area"] or "—",
            address=o["address"] or "—",
            applicant=o["applicant"] or "—",
            phone=o["phone"] or "",
            dispatchDate=o["dispatchDate"] or "—",
            amount=money(o["total"]),
            dateKey=o["dispatchDate"] or "",
            qrsmall=qr_block(o),
            items=items_html,
            bills=bill_html,
            media=media_section(o),
            ops=OPS.format(no=no),
        )
        atomic_write(SITE / f"o-{no}.html", html_txt)
    return set(seen)


def render_cards(unit: dict) -> str:
    if not unit["orders"]:
        return ""
    out = []
    show_owner = unit["name"] == OWNER_UNIT
    for o in unit["orders"]:
        items_html, bill_html = order_items_bills(o)
        owner = (o.get("owner") or "") if show_owner else ""
        owner_kv = (f'<div class="kv owner"><span>维修负责人</span>'
                    f'<span class="owner-name">{html.escape(owner)}</span></div>') if owner else ""
        out.append(CARD.format(
            status=o["status"],
            statusText="已维修" if o["status"] == "done" else "待维修",
            no=o["no"] or "—",
            loc=o["area"] or "—",
            address=o["address"] or "—",
            applicant=o["applicant"] or "—",
            phone=o["phone"] or "",
            applyDate=o["applyDate"] or "—",
            dispatchDate=o["dispatchDate"] or "—",
            dateKey=o["dispatchDate"] if o["dispatchDate"] != "—" else "",
            amtRaw=f'{o["total"]:.2f}',
            owner=html.escape(owner, quote=True),
            owner_kv=owner_kv,
            items="".join(items_html),
            bills=bill_html,
            qrsmall=qr_block(o),
            media=media_section(o),
            ops=OPS.format(no=o["no"]) if o["no"] else "",
        ))
    return "".join(out)


def atomic_write(path: Path, text: str) -> None:
    """先写临时文件再原子替换。

    serve.py 会在后台刷新数据，而供应商可能正好在这时扫码。
    直接 write_text 会出现「文件已被截断但还没写完」的瞬间，
    扫码的人就拿到半截 HTML（白屏或样式全丢）。os.replace 是原子的，
    读到的要么是旧的完整版，要么是新的完整版。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_pages(ds: dict) -> list[dict]:
    """每家单位 → site/u-<token>.html。

    **文件名只用令牌，不用序号**：序号（u01/u02…）会随单量排序变化而漂移，
    同一家单位换了文件名 → 已发出去的二维码立刻失效。令牌由单位名哈希而来，
    只要单位名不变，地址就永远不变。
    """
    SITE.mkdir(parents=True, exist_ok=True)
    manifest = []
    for u in ds["units"]:
        slug = f"u-{unit_token(u['name'])}"
        st = u["stats"]
        # 维修负责人筛选：仅国锴装饰页显示，选项为该单位实际出现的负责人
        owner_tabs = ""
        if u["name"] == OWNER_UNIT:
            counts: dict[str, int] = {}
            for o in u["orders"]:
                own = o.get("owner") or OWNER_DEFAULT
                counts[own] = counts.get(own, 0) + 1
            order_own = [x for x in ("陈路", "杨建华", OWNER_DEFAULT) if x in counts]
            order_own += [x for x in sorted(counts) if x not in order_own]
            btns = [f'<button class="on" data-o="all">全部负责人 <span class="tn">{st["total"]}</span></button>']
            for own in order_own:
                btns.append(f'<button data-o="{html.escape(own, quote=True)}">'
                            f'{html.escape(own)} <span class="tn">{counts[own]}</span></button>')
            owner_tabs = ('<div class="own-tabs" id="own-tabs">'
                          + "".join(btns) + '</div>')
        page_html = PAGE.format(
            css=CSS,
            overlays=OVERLAYS,
            unit=u["name"],
            rev=ds["rev"],
            generated_at=ds["generated_at"],
            total=st["total"], done=st["done"], pending=st["pending"],
            amount=money(st["amount"]),
            owner_tabs=owner_tabs,
            cards=render_cards(u),
        )
        body = f"{slug}.html"
        atomic_write(SITE / body, page_html)
        manifest.append({"name": u["name"], "slug": slug, "stats": st})
    payload = json.dumps({"generated_at": ds["generated_at"], "rev": ds["rev"],
                          "built_at": ds["built_at"], "units": manifest},
                         ensure_ascii=False, indent=2)
    atomic_write(DATA / "units.json", payload)
    # 对外只放一个仅含 rev 的文件。⚠ 千万不要把 units.json 放进 SITE/：
    # 隧道是公网可达的，units.json 含全部 30 家单位的名称+令牌，
    # 谁下载一次就等于拿到全部钥匙（2026-11-05 发现并修复的泄露）。
    # 页面轮询只需要 rev，所以公开 rev.json 就够了。
    atomic_write(SITE / "data" / "rev.json",
                 json.dumps({"generated_at": ds["generated_at"], "rev": ds["rev"]},
                            ensure_ascii=False))
    # 兜底：清掉历史版本留在公开目录里的 units.json
    stale = SITE / "data" / "units.json"
    if stale.exists():
        stale.unlink(missing_ok=True)
    # 每单独立转发页 + 报修媒体随站发布
    keep_o = {f"o-{no}.html" for no in write_order_pages(ds)}
    copy_media()
    for old in SITE.glob("o-*.html"):
        if old.name not in keep_o:
            old.unlink(missing_ok=True)
            print(f"已清理失效单页 {old.name}", file=sys.stderr)
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--unit", help="只处理指定维修单位")
    args = ap.parse_args(argv)

    for d in (SITE, DATA, QRDIR):
        d.mkdir(parents=True, exist_ok=True)

    ds = build_dataset(args.unit)
    if not ds["units"]:
        print("没有找到匹配的维修单位数据", file=sys.stderr)
        return 1
    manifest = write_pages(ds)

    # 清掉已经不在名单里的旧页面：单位改名/删除后，残留页面还能被旧二维码打开，
    # 显示的是过期数据。只删本程序自己的 u-*.html，不碰 index.html 与 assets。
    keep = {f"{m['slug']}.html" for m in manifest}
    for old in SITE.glob("u-*.html"):
        if old.name not in keep:
            old.unlink(missing_ok=True)
            print(f"已清理失效页面 {old.name}", file=sys.stderr)

    print(json.dumps({"generated_at": ds["generated_at"], "rev": ds["rev"],
                      "units": manifest}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
