#!/usr/bin/env python3
"""Diagrams for "Amazon Quick 通过 OAuth 接入内网 OA 的 MCP 连接器". Run via scripts/export.sh."""
import os
import sys

sys.path.insert(0, os.path.expanduser("~/.claude/skills/arch-doc-pdf/scripts"))
from drawio_lib import ACC, BLUE, CRIT, CYAN, EDGE, EDGE2, Diagram, sub  # noqa: E402,F401

OA_FILL, OA_STROKE = "#FFF7EC", "#ED7100"
INTRA_FC = "fontColor=light-dark(#ED7100,#F59D42);"
NUM = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


# ---------------------------------------------------------------- 00 chain (lite page 1)
def chain():
    d = Diagram("chain", 1600, 700)
    d.lane("A&nbsp;授权（一次）", 20, 190, "#3370FF", "#F3F7FF")
    d.lane("B&nbsp;调用（每次）", 230, 250, "#ED7100", "#FFF8F0")
    d.lane("C&nbsp;审计与告警", 520, 170, "#CD2264", "#FDF3F7")

    # lane A
    q1 = d.icon(sub("① Quick 连接器", "Sign in · PKCE · resource"), "quicksight", "net", 100, 80, 52, fs=11)
    asv = d.box(sub("② MCP 授权服务", "mcp.example.com/oauth/*<br>自建 OAuth 2.1 AS"), 330, 70, 220, 76,
                fill="#E8F0FF", stroke="#3370FF")
    m1 = d.box(sub("③-1 模式一：OA OAuth", "oa.example.com/oauth/authorize"), 640, 40, 250, 60,
               fill=OA_FILL, stroke=OA_STROKE)
    m2 = d.box(sub("③-2 模式二：Cookie 桥", "oa.example.com/_/mcp/auth"), 640, 120, 250, 60,
               fill=OA_FILL, stroke=OA_STROKE)
    vault = d.box(sub("④ 自有令牌", "access 1 h · refresh 轮换<br>OA 凭证加密留在服务端"), 990, 70, 240, 76,
                  fill="#E8F0FF", stroke="#3370FF")
    tv = d.box(sub("Quick 令牌库", "自动刷新"), 1330, 80, 180, 56, stroke="#8C4FFF")
    d.edge(q1, asv, "", ex=(1, 0.5), en=(0, 0.5))
    d.edge(asv, m1, "A", ex=(1, 0.3), en=(0, 0.5), fs=10)
    d.edge(asv, m2, "B", ex=(1, 0.7), en=(0, 0.5), fs=10)
    d.edge(m1, vault, "", ex=(1, 0.5), en=(0, 0.3))
    d.edge(m2, vault, "", ex=(1, 0.5), en=(0, 0.7))
    d.edge(vault, tv, "", ex=(1, 0.5), en=(0, 0.5))

    # lane B
    qc = d.icon(sub("⑤ Chat / Flow / Agent", "tools/call + Bearer"), "quicksight", "net", 100, 320, 52, fs=11)
    cf = d.icon(sub("⑥ CloudFront", "WAF · Lambda@Edge<br>唯一公网入口"), "cloudfront", "net", 360, 320, 52, fs=11)
    lam = d.icon(sub("⑦ MCP Server", "Lambda（VPC）<br>验令牌 · 映射 OA 凭证"), "lambda", "compute", 620, 320, 52,
                 fs=11)
    vpn = d.icon(sub("⑧ 专用链路", "Site-to-Site VPN / DX"), "site_to_site_vpn", "net", 880, 320, 52, fs=11)
    d.box("企业内网（不对公网开放）", 1080, 245, 480, 225, fill="none", stroke=OA_STROKE, dashed=1, fs=12,
          valign="top", fc=INTRA_FC)
    ngx = d.box(sub("⑨ nginx 网关", "mTLS · 仅放通 VPC 网段"), 1110, 315, 180, 66, stroke=OA_STROKE)
    oa = d.box(sub("⑩ OA 系统", "API / 页面"), 1360, 315, 170, 66, fill=OA_FILL, stroke=OA_STROKE)
    d.edge(tv, qc, "令牌", style=EDGE2, dashed=1, ex=(0.5, 1), en=(0.5, 0), pts=[(1420, 215), (126, 215)], fs=10)
    d.edge(qc, cf, "", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(cf, lam, "", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(lam, vpn, "", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(vpn, ngx, "", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(ngx, oa, "", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.text("关键安全属性：Quick 只持有 MCP 自签令牌；<br>OA 令牌 / Cookie 不出服务端；OA 只对内网开放",
           90, 425, 520, 46, fs=13, bold=1, fc="fontColor=light-dark(#ED7100,#F59D42);")

    # lane C
    cw = d.icon(sub("⑪ CloudWatch Logs", "每次工具调用：用户 · 工具 · 结果"), "cloudwatch", "mgmt", 360, 580, 52, fs=11)
    ct = d.icon(sub("CloudTrail", "连接器创建 / 修改"), "cloudtrail", "mgmt", 120, 580, 52, fs=11)
    nlog = d.box(sub("内网日志", "nginx / 桥接服务 / OA 审计"), 1110, 575, 200, 60, stroke=OA_STROKE)
    alarm = d.box(sub("⑫ 告警", "CloudWatch 告警 → SNS → IM 群"), 760, 575, 240, 60, fill="#E8F0FF",
                  stroke="#3370FF")
    d.edge(lam, cw, "", style=CYAN, ex=(0.5, 1), en=(0.5, 0), pts=[(646, 500), (386, 500)])
    d.edge(cw, alarm, "", style=BLUE, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(ngx, nlog, "", style=CYAN, ex=(0.5, 1), en=(0.5, 0))
    d.edge(nlog, alarm, "", style=BLUE, w=2.5, ex=(0, 0.5), en=(1, 0.5))
    d.save("00-chain.drawio")


# ---------------------------------------------------------------- 01 overall
def overall():
    d = Diagram("overall", 1600, 1000)
    d.box("Amazon Quick（AWS 托管）", 20, 60, 300, 520, fill="#F5F0FF", stroke="#8C4FFF", fs=14, valign="top",
          fc="fontColor=light-dark(#8C4FFF,#B794FF);")
    d.group("AWS Cloud · 你的账号（示例 us-east-1）", 360, 20, 800, 960, "group_aws_cloud_alt", "#232F3E")
    d.box("企业内网（IDC / 办公网）", 1200, 20, 380, 960, fill=OA_FILL, stroke=OA_STROKE, fs=14, valign="top",
          fc=INTRA_FC)

    # Quick column
    q = d.icon(sub("Chat · Flows · Agents", "MCP 客户端"), "quicksight", "net", 60, 120, 60, fs=12)
    tv = d.box(sub("令牌库（Token vault）", "存 MCP 自有 access / refresh<br>自动刷新"), 50, 270, 240, 70,
               stroke="#8C4FFF")
    d.box(sub("连接器配置", "MCP 端点 https://mcp.example.com/mcp<br>User authentication · 手工 Client ID/Secret<br>"
              "回调 https://{region}.quicksight.aws.amazon.com<br>/sn/oauthcallback"),
          50, 380, 240, 120, stroke="#8C4FFF", fs=11, align="left")
    d.edge(q, tv, "", style=EDGE2, ex=(0.5, 1), en=(0.5, 0), dashed=1)

    # Edge
    cf = d.icon(sub("CloudFront + WAF", "mcp.example.com"), "cloudfront", "net", 400, 120, 60)
    le = d.icon(sub("Lambda@Edge", "body SHA-256（POST）"), "lambda", "compute", 400, 290, 48, fs=11)
    d.edge(cf, le, "", style=EDGE2, ex=(0, 0.5), en=(0, 0.5), dashed=1, pts=[(385, 150), (385, 314)])

    d.group("Region", 600, 70, 540, 890, "group_region", "#00A4A6", dashed=1)
    furl = d.box(sub("Lambda Function URL", "AuthType AWS_IAM · 仅 OAC 可调"), 630, 120, 230, 60, stroke="#ED7100")
    d.group("VPC（私有子网，无 IGW 路由）", 620, 220, 500, 480, "group_vpc2", "#8C4FFF")
    mcp = d.icon(sub("oa-mcp 函数", "/mcp  ·  /oauth/*<br>/.well-known/*"), "lambda", "compute", 660, 280, 60)
    d.box(sub("函数内模块", "MCP JSON-RPC · OAuth AS<br>令牌映射 · 上游适配器<br>（模式一 OAuth / 模式二桥）"),
          820, 270, 270, 90, stroke="#ED7100", fs=11, align="left")
    vpce = d.icon(sub("VPC 端点", "DynamoDB(GW) · KMS<br>Secrets Manager · Logs"), "endpoints", "net", 660, 440, 52,
                  fs=11)
    r53 = d.icon(sub("Route 53 Resolver", "出站端点 · 转发 *.example.com"), "route_53", "net", 900, 440, 52, fs=11)
    tgw = d.icon(sub("VGW / TGW", ""), "transit_gateway", "net", 660, 590, 52, fs=11)
    vpn = d.icon(sub("Site-to-Site VPN", "或 Direct Connect"), "site_to_site_vpn", "net", 900, 590, 52, fs=11)

    ddb = d.icon(sub("DynamoDB", "授权事务 · 授权码 · refresh<br>OA 凭证（KMS 信封加密）"), "dynamodb", "db",
                 640, 760, 52, fs=11)
    kms = d.icon(sub("KMS", "信封加密 OA 凭证"), "key_management_service", "sec", 820, 760, 52, fs=11)
    sm = d.icon(sub("Secrets Manager", "Client 密钥 · mTLS 证书<br>桥公钥"), "secrets_manager", "sec", 980, 760,
                52, fs=11)
    cw = d.icon(sub("CloudWatch", "审计日志 · 告警"), "cloudwatch", "mgmt", 400, 760, 52, fs=11)

    # intranet
    br = d.users(sub("员工浏览器", "办公网 / VPN"), 1250, 80)
    fw = d.box(sub("防火墙 / VPN", "仅 VPC 网段→443"), 1230, 580, 160, 60, stroke="#b85450",
               fill="#FDECEC")
    ngx = d.box(sub("nginx  oa.example.com", "location /  →  OA<br>location /_/mcp/  →  桥接服务（模式二）<br>"
                    "server oa-mcp-gw（mTLS）→ OA API"),
                1230, 380, 320, 110, stroke=OA_STROKE, fs=11, align="left")
    brg = d.box(sub("mcp-auth-bridge", "读 Cookie · 同意页 · 签断言<br>Cookie 托管（Redis 加密）"), 1230, 250, 200, 90,
                stroke=OA_STROKE, fs=11, align="left")
    oa = d.box(sub("OA 系统", "OAuth 授权服务（模式一）<br>会话 Cookie / API"), 1230, 720, 320, 90, fill="#FFFFFF",
               stroke=OA_STROKE)
    dns = d.box(sub("企业 DNS", "oa.example.com 内网解析"), 1230, 860, 320, 60, stroke="#879596")

    # edges: browser OAuth hops (blue dashed)
    d.edge(br, cf, "① 授权窗口 /oauth/authorize", style=BLUE, dashed=1, ex=(0, 0.5), en=(1, 0.2), fs=10,
           pts=[(1180, 110), (1180, 50), (480, 50), (480, 132)])
    d.edge(br, ngx, "②", style=BLUE, dashed=1, ex=(1, 0.5), en=(1, 0.2), fs=10,
           pts=[(1570, 110), (1570, 402)])
    d.edge(q, cf, "③ tools/call  Bearer", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(cf, furl, "OAC SigV4", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5), fs=10)
    d.edge(furl, mcp, "", style=ACC, w=2.5, ex=(0.2, 1), en=(0.5, 0))
    d.edge(mcp, tgw, "", style=ACC, w=2.5, ex=(0, 0.5), en=(0, 0.5), pts=[(640, 310), (640, 616)])
    d.edge(tgw, vpn, "", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5))
    d.edge(vpn, fw, "④ IPsec", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.5), fs=10)
    d.edge(fw, ngx, "", style=ACC, w=2.5, ex=(0.5, 0), en=(0.5, 1))
    d.edge(ngx, oa, "⑤ 带 OA 凭证", style=ACC, w=2.5, ex=(0.85, 1), en=(0.85, 0), fs=10)
    d.edge(ngx, brg, "", style=EDGE, ex=(0.3, 0), en=(0.3, 1), both=True)
    d.edge(mcp, vpce, "", style=EDGE2, ex=(0.5, 1), en=(0.5, 0), dashed=1)
    d.edge(mcp, cw, "日志", style=CYAN, ex=(0, 0.8), en=(0.5, 0), pts=[(560, 328), (560, 700), (426, 700)], fs=10)
    d.edge(r53, dns, "DNS 转发", style=EDGE2, dashed=1, ex=(1, 0.5), en=(0, 0.5),
           pts=[(1180, 466), (1180, 890)], fs=10)
    d.save("01-overall.drawio")


# ---------------------------------------------------------------- 02 decision tree
def decision():
    d = Diagram("decision", 1600, 760)
    q = dict(fill="#FFFFFF", stroke="#3370FF", fs=13)
    s = d.box(sub("开始：评估 OA 的授权能力", "找 OA 厂商 / 运维确认以下问题"), 40, 330, 220, 80, fill="#E8F0FF",
              stroke="#3370FF")
    q1 = d.box(sub("Q1 OA 是否提供 OAuth 2.0 授权码模式？", "能注册客户端，有 authorize / token 端点"), 330, 320,
               300, 100, **q)
    q2 = d.box(sub("Q2 OA 授权服务是否同时满足：", "PKCE S256 · RFC 8414/OIDC 元数据<br>"
                   "按 resource 签发 aud · OA API 接受该令牌"), 720, 110, 320, 110, **q)
    q3 = d.box(sub("Q3 OA 是否有服务端 API 可以“指定用户”调用？", "服务账号 / AppKey + userId<br>能按用户鉴权"),
               720, 520, 320, 110, **q)
    a1 = d.box(sub("模式一 · 1A  直连", "Quick 直接以 OA 为授权服务器<br>OA 不在公网时用 auth-server VPC 连接<br>"
                   "要求高，传统 OA 很少满足"), 1130, 30, 420, 110, fill="#F3F7FF", stroke="#879596", fs=13)
    a2 = d.box(sub("模式一 · 1B  授权代理（推荐）", "MCP 自建 AS，向上做 OA 的 OAuth 客户端<br>"
                   "OA 令牌加密存服务端，Quick 只拿自有令牌"), 1130, 180, 420, 110, fill="#FFF3E0",
               stroke="#ED7100", fs=13)
    a3 = d.box(sub("模式二 · 2B  身份桥（推荐）", "/_/mcp/auth 读 Cookie 只确认“是谁”<br>"
                   "调用 OA 用服务账号 + userId，Cookie 不保存"), 1130, 440, 420, 110, fill="#FFF3E0",
               stroke="#ED7100", fs=13)
    a4 = d.box(sub("模式二 · 2A  会话桥（兜底）", "托管 OA 会话 Cookie（内网 Redis 加密）<br>"
                   "nginx auth_request 注入 Cookie 转发；需保活、会过期"), 1130, 590, 420, 110,
               fill="#FDECEC", stroke="#b85450", fs=13)
    d.edge(s, q1, "", ex=(1, 0.5), en=(0, 0.5))
    d.edge(q1, q2, "是", style=ACC, w=2.5, ex=(0.5, 0), en=(0, 0.5), pts=[(480, 165)])
    d.edge(q1, q3, "否", style=CRIT, w=2.5, ex=(0.5, 1), en=(0, 0.5), pts=[(480, 575)])
    d.edge(q2, a1, "全部满足", ex=(1, 0.3), en=(0, 0.5), pts=[(1085, 143), (1085, 85)])
    d.edge(q2, a2, "任一不满足（常见）", style=ACC, w=2.5, ex=(1, 0.7), en=(0, 0.5),
           pts=[(1085, 187), (1085, 235)], fs=10)
    d.edge(q3, a3, "有", style=ACC, w=2.5, ex=(1, 0.3), en=(0, 0.5), pts=[(1085, 553), (1085, 495)])
    d.edge(q3, a4, "没有", style=CRIT, ex=(1, 0.7), en=(0, 0.5), pts=[(1085, 597), (1085, 645)])
    d.text("四条路线对 Quick 完全一样：同一个 MCP 端点、同一套 /.well-known 元数据、同一个 Client ID；"
           "差别只在 MCP 授权服务“向上游”怎么拿 OA 身份与凭证。", 330, 690, 760, 50, fs=13, bold=1,
           fc="fontColor=light-dark(#ED7100,#F59D42);")
    d.save("02-decision.drawio")


# ---------------------------------------------------------------- sequence helper
def seq(name, parts, msgs, w=1600, top=20, step=44, notes=()):
    """parts: [(label, fill, stroke)]; msgs: [(from, to, text, style)] or ('note', idx, text)."""
    n = len(parts)
    gap = (w - 80) / n
    xs = [40 + gap * i + gap / 2 for i in range(n)]
    h = top + 90 + step * (len(msgs) + 1)
    d = Diagram(name, w, int(h))
    for (label, fill, stroke), x in zip(parts, xs):
        d.box(label, x - 110, top, 220, 64, fill=fill, stroke=stroke, fs=12)
        d.raw("", x, top + 64, 2, h - top - 74, "line;direction=south;html=1;strokeWidth=1;dashed=1;"
              "strokeColor=light-dark(#879596,#A8B4B5);")
    y = top + 100
    k = 0
    for m in msgs:
        if m[0] == "note":
            _, i, text, fill = m
            d.box(text, xs[i] - 190, y - 16, 380, 34, fill=fill, stroke="#879596", fs=11, bold=0)
        elif m[0] == "band":
            _, text = m
            d.box(text, 40, y - 14, w - 80, 28, fill="#F2F3F3", stroke="#D5DBDB", fs=11, bold=1)
        else:
            a, b, text, style = m
            k += 1
            pa = d.raw("", xs[a], y, 1, 1, "ellipse;fillColor=none;strokeColor=none;")
            pb = d.raw("", xs[b], y, 1, 1, "ellipse;fillColor=none;strokeColor=none;")
            dashed = 1 if style == "ret" else 0
            st = {"req": EDGE, "ret": EDGE2, "acc": ACC, "blue": BLUE, "crit": CRIT}[style]
            d.edge(pa, pb, "", style=st, dashed=dashed, w=2 if style != "acc" else 2.5)
            x0 = min(xs[a], xs[b])
            d.text(f"{NUM[k - 1]} {text}", x0 + 10, y - 24, min(900, w - 50 - x0), 22, fs=12, bold=1,
                   fc="fontColor=light-dark(#232F3E,#BDC7D4);")
        y += step
    return d


P_BROWSER = ("员工浏览器<br><span style='font-weight:normal;font-size:11px'>办公网 / VPN</span>", "#FFFFFF", "#232F3E")
P_QUICK = ("Amazon Quick<br><span style='font-weight:normal;font-size:11px'>MCP 客户端 · 令牌库</span>", "#F5F0FF",
           "#8C4FFF")
P_AS = ("MCP 授权服务<br><span style='font-weight:normal;font-size:11px'>mcp.example.com/oauth</span>", "#E8F0FF",
        "#3370FF")
P_MCP = ("MCP Server<br><span style='font-weight:normal;font-size:11px'>mcp.example.com/mcp</span>", "#E8F0FF",
         "#3370FF")


def mode1():
    parts = [P_BROWSER, P_QUICK, P_AS, P_MCP,
             ("OA 授权服务<br><span style='font-weight:normal;font-size:11px'>内网 /oauth/*</span>", OA_FILL, OA_STROKE),
             ("OA API<br><span style='font-weight:normal;font-size:11px'>内网</span>", OA_FILL, OA_STROKE)]
    msgs = [
        ("band", "阶段 1  发现（管理员创建连接器时、用户首次 Sign in 时）"),
        (1, 3, "POST /mcp（无令牌）", "req"),
        (3, 1, "401  WWW-Authenticate: Bearer resource_metadata=…", "ret"),
        (1, 2, "GET /.well-known/oauth-protected-resource、oauth-authorization-server", "req"),
        ("band", "阶段 2  授权（两段 OAuth：Quick→MCP AS，MCP AS→OA）"),
        (1, 0, "打开授权窗口", "blue"),
        (0, 2, "GET /oauth/authorize?client_id&redirect_uri&state&code_challenge(S256)&resource", "blue"),
        ("note", 2, "校验 client_id / redirect_uri 精确匹配，保存事务 txn（10 分钟）", "#FFFFFF"),
        (2, 0, "302 → oa.example.com/oauth/authorize?state=txn&code_challenge=PKCE₂", "blue"),
        (0, 4, "OA 登录（复用已登录会话）+ 同意", "blue"),
        (4, 0, "302 → mcp.example.com/oauth/callback/oa?code=c₂&state=txn", "blue"),
        (0, 2, "GET /oauth/callback/oa", "blue"),
        (2, 4, "POST token（c₂ + verifier₂，经 VPN）", "acc"),
        (4, 2, "OA access / refresh token → KMS 加密写 DynamoDB", "ret"),
        (2, 0, "302 → {region}.quicksight.aws.amazon.com/sn/oauthcallback?code=c₁&state", "blue"),
        (0, 1, "回调交给 Quick", "blue"),
        (1, 2, "POST /oauth/token（c₁ + code_verifier + resource）", "req"),
        (2, 1, "access_token（不透明，绑定 resource，1 h）+ refresh_token（轮换）", "ret"),
        ("band", "阶段 3  调用（Chat / Flow / Agent，每次）"),
        (1, 3, "tools/call  Authorization: Bearer <MCP 令牌>", "acc"),
        ("note", 3, "查令牌哈希 · resource · exp → 取该用户 OA 令牌", "#FFFFFF"),
        (3, 5, "GET /api/…  Authorization: Bearer <OA 令牌>（经 VPN）", "acc"),
        (5, 3, "业务数据", "ret"),
        (3, 1, "tool result（≤ 5 分钟）", "ret"),
    ]
    seq("mode1", parts, msgs, step=40).save("03-mode1-seq.drawio")


def mode2():
    p_svc = ("MCP 服务<br><span style='font-weight:normal;font-size:11px'>/oauth/* 授权 · /mcp 工具</span>",
             "#E8F0FF", "#3370FF")
    parts = [P_BROWSER, P_QUICK, p_svc,
             ("nginx<br><span style='font-weight:normal;font-size:11px'>oa.example.com（内网）</span>", OA_FILL, OA_STROKE),
             ("mcp-auth-bridge<br><span style='font-weight:normal;font-size:11px'>/_/mcp/*（内网）</span>", OA_FILL,
              OA_STROKE),
             ("OA 系统<br><span style='font-weight:normal;font-size:11px'>会话 Cookie / API</span>", OA_FILL, OA_STROKE)]
    msgs = [
        ("band", "阶段 1  发现：与模式一相同（401 → PRM → AS 元数据），Quick 打开授权窗口"),
        (0, 2, "GET /oauth/authorize?client_id&redirect_uri&state&code_challenge&resource", "blue"),
        (2, 0, "302 → oa.example.com/_/mcp/auth?txn=…&sig=HMAC(txn)", "blue"),
        (0, 3, "GET /_/mcp/auth（浏览器自动带上 OA 域 Cookie）", "blue"),
        (3, 4, "proxy_pass（原样转发 Cookie、X-Forwarded-*）", "req"),
        (4, 5, "GET /api/session/current（带 Cookie）", "req"),
        (5, 4, "200 当前用户 / 401 未登录", "ret"),
        ("note", 4, "未登录：302 到 OA 登录页，returnUrl=/_/mcp/auth?txn=…", "#FDECEC"),
        (4, 0, "200 同意页（同站页面，含 CSRF token）", "ret"),
        (0, 4, "POST /_/mcp/auth/approve（同站请求：Strict Cookie 也会带上）", "blue"),
        ("note", 4, "2B：只记录 userId │ 2A：Cookie 加密存 Redis → grant_id", "#FFFFFF"),
        (4, 0, "自动提交表单 → mcp.example.com/oauth/callback/oa-bridge（assertion，ES256，60 s）", "blue"),
        (0, 2, "POST assertion", "blue"),
        ("note", 2, "验签 · aud · exp · txn 匹配 · jti 一次性", "#FFFFFF"),
        (2, 0, "302 → Quick 回调 ?code=c₁&state", "blue"),
        (1, 2, "POST /oauth/token（PKCE + resource）→ MCP 自有令牌", "req"),
        ("band", "阶段 2  调用：MCP Server 经 VPN + mTLS 进入 oa-mcp-gw（nginx）"),
        (1, 2, "tools/call  Bearer <MCP 令牌>", "acc"),
        (2, 3, "/_/mcp/api/…  X-MCP-User · X-MCP-Grant（mTLS）", "acc"),
        (3, 4, "auth_request /_/mcp/resolve → 200 + X-OA-Cookie │ 401", "req"),
        (3, 5, "proxy_pass OA API（2A 注入 Cookie │ 2B 服务账号 + userId）", "acc"),
        (5, 2, "业务数据", "ret"),
        (2, 1, "tool result", "ret"),
    ]
    seq("mode2", parts, msgs, step=42).save("04-mode2-seq.drawio")


# ---------------------------------------------------------------- 05 credential boundaries
def boundaries():
    d = Diagram("boundaries", 1600, 550)
    cols = [("Amazon Quick", "#F5F0FF", "#8C4FFF", 40),
            ("MCP 服务（AWS 账号）", "#E8F0FF", "#3370FF", 560),
            ("企业内网", OA_FILL, OA_STROKE, 1080)]
    for t, f, s, x in cols:
        d.box(t, x, 20, 480, 370, fill=f, stroke=s, fs=15, valign="top")
    a = d.box(sub("凭证 ①  MCP 自有令牌", "签发方：MCP 授权服务（256 位随机，不透明）<br>绑定 resource = https://mcp.example.com/mcp<br>"
                  "access 1 h · refresh 30 天、每次轮换<br>存放：Quick 令牌库；服务端只存 SHA-256"), 80, 80, 400, 130, stroke="#8C4FFF",
              fs=13, align="left")
    b = d.box(sub("凭证 ②  OA 上游凭证", "模式一：OA access / refresh token<br>模式二 2B：无（服务账号在 ③）<br>"
                  "模式二 2A：grant_id（指向内网 Cookie）<br>存放：DynamoDB，KMS 信封加密，按 sub 分区"), 600, 80,
              400, 150, stroke="#3370FF", fs=13, align="left")
    c = d.box(sub("凭证 ③  通道凭证", "VPN IPsec + mTLS 客户端证书<br>（Secrets Manager，90 天轮换）<br>"
                  "2B：OA 服务账号 AppKey（只在内网）"), 1120, 80, 400, 130, stroke=OA_STROKE, fs=13,
              align="left")
    d.box(sub("Quick 看不到", "OA 令牌、OA Cookie、OA 密码<br>（MCP 规范：禁止令牌透传）"), 80, 260, 400, 90,
          fill="#FFFFFF", stroke="#879596", fs=12, align="left")
    d.box(sub("MCP 服务看不到", "OA 密码；模式二 2A 下也看不到 Cookie 明文<br>（只持有 grant_id）"), 600, 280, 400, 90,
          fill="#FFFFFF", stroke="#879596", fs=12, align="left")
    d.box(sub("公网看不到", "OA 任何端点；nginx 只监听内网，<br>oa-mcp-gw 只放通 VPC 网段 + mTLS"), 1120, 260, 400, 90,
          fill="#FFFFFF", stroke="#879596", fs=12, align="left")
    d.edge(a, b, "每次调用验 ① → 取 ②", style=ACC, w=2.5, ex=(1, 0.5), en=(0, 0.4), fs=11)
    d.edge(b, c, "② + ③ 访问 OA", style=ACC, w=2.5, ex=(1, 0.4), en=(0, 0.5), fs=11)
    d.box(sub("吊销路径", "用户离职 / 停用：OA 停账号 → 上游 refresh 失败或会话失效 → MCP 删除 ② 并吊销 ① 的 refresh → "
              "下次调用 401，Quick 要求重新登录<br>管理员紧急吊销：DynamoDB 按 sub 删除令牌与授权记录，立即生效（不透明令牌每次调用都查库）"),
          40, 420, 1520, 110, fill="#FFFFFF", stroke="#b85450", fs=13, align="left")
    d.save("05-boundaries.drawio")


if __name__ == "__main__":
    chain()
    overall()
    decision()
    mode1()
    mode2()
    boundaries()
