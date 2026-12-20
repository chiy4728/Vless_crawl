import base64
import html
import json
import re
import socket
import sys
import urllib.parse
from collections import Counter

import requests

# 抓取源，可添加多个地址，结果会合并去重
SOURCES = [
    "https://alvin9999.com/v2ray%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7/",
]

# 备用源：主源抓不到任何节点时才使用
FALLBACK_SOURCES = [
    "https://gitlab.com/zhifan999/fq/-/wikis/v2ray%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7",
    "https://github.com/Alvin9999-max/fanqiang/wiki/v2ray%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7",
]

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 支持的节点协议（ssr/hysteria2 等长协议名放前面）
NODE_RE = re.compile(
    r"(?:vmess|vless|ssr?|trojan|anytls|hysteria2?|hy2|tuic)://[^\s<>\"']+",
    re.IGNORECASE,
)

# Cloudflare 邮箱保护：<a data-cfemail="..."> 里藏着节点密码等原文
CFEMAIL_ANCHOR_RE = re.compile(
    r'<a\b[^>]*\bdata-cfemail="([0-9a-fA-F]+)"[^>]*>.*?</a>',
    re.DOTALL | re.IGNORECASE,
)

# 不带协议头的 VMess Base64 节点
RAW_VMESS_RE = re.compile(
    r"(?:[^a-zA-Z0-9+/=]|^)((?:ew|ey)[a-zA-Z0-9+/=]{50,})(?:[^a-zA-Z0-9+/=]|$)"
)

# Windows 控制台默认不是 UTF-8，避免打印中文时报错
if hasattr(sys.stdout, "reconfigure") and (sys.stdout.encoding or "").lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def decode_cfemail(value):
    """还原 Cloudflare 的 data-cfemail 混淆（第一个字节是异或密钥）。"""
    data = bytes.fromhex(value)
    if not data:
        return ""
    key = data[0]
    return "".join(chr(byte ^ key) for byte in data[1:])


def b64_decode_any(value):
    """解码 base64，自动兼容 urlsafe 和缺少 padding 的情况。"""
    value = value.strip()
    value += "=" * (-len(value) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return decoder(value).decode("utf-8")
        except Exception:
            continue
    return ""


def parse_vmess(link):
    """解析 vmess:// 的 base64 JSON，无效时返回 None。"""
    payload = link[len("vmess://"):].strip()
    if not payload:
        return None
    payload += "=" * (-len(payload) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            data = json.loads(decoder(payload).decode("utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and data.get("add") and data.get("port"):
            return data
    return None


def dedupe_key(link):
    """去重标识：vmess 按 地址+端口+UUID，其它协议按不带参数的链接。"""
    if link.lower().startswith("vmess://"):
        data = parse_vmess(link)
        if data:
            return "vmess|{}|{}|{}".format(
                str(data.get("add", "")).strip().lower(),
                str(data.get("port", "")).strip(),
                str(data.get("id", "")).strip().lower(),
            )
    positions = [pos for pos in (link.find("?"), link.find("#")) if pos != -1]
    return link[: min(positions)] if positions else link


def advanced_deduplication(links):
    """
    对代理链接列表进行高级去重。
    核心部分相同的链接只保留参数最全（字符串最长）的那一个。
    """
    processed_links = {}
    for link in links:
        key = dedupe_key(link)
        if key not in processed_links or len(link) > len(processed_links[key]):
            processed_links[key] = link
    return list(processed_links.values())


def fetch_page(url):
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    response.raise_for_status()
    return response.text


def extract_links(content):
    """从页面内容中提取所有节点链接（已处理混淆和 HTML 转义）。"""
    # 先把 Cloudflare 混淆的邮箱/密码还原成明文
    content = CFEMAIL_ANCHOR_RE.sub(lambda m: decode_cfemail(m.group(1)), content)

    links = [match.group(0) for match in NODE_RE.finditer(content)]

    # 不带协议头的 VMess Base64，解码校验通过才添加，避免误抓普通 base64
    for raw in RAW_VMESS_RE.findall(content):
        candidate = "vmess://" + raw.strip()
        if parse_vmess(candidate):
            links.append(candidate)

    cleaned = []
    for link in links:
        link = html.unescape(link).strip().rstrip(").,;")
        # 丢弃残缺的 vmess 链接
        if link.lower().startswith("vmess://") and parse_vmess(link) is None:
            continue
        cleaned.append(link)
    return cleaned


def split_uri(link):
    """拆分节点 URI：返回 (query 字典, 主机, 端口, 名称, 用户信息)。"""
    parsed = urllib.parse.urlsplit(link)
    query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    host = parsed.hostname or ""
    port = parsed.port
    name = urllib.parse.unquote(parsed.fragment) if parsed.fragment else ""
    netloc = parsed.netloc
    userinfo = netloc.rsplit("@", 1)[0] if "@" in netloc else ""
    return query, host, port, name, userinfo


def split_alpn(value):
    return [item for item in (value or "").split(",") if item]


def truthy(value):
    return str(value).lower() in ("1", "true", "yes")


def parse_node(link):
    """把节点 URI 转成 mihomo (Clash.Meta) 的 proxy 字典，不支持时返回 None。"""
    scheme = link.split("://", 1)[0].lower()
    parsers = {
        "vmess": parse_vmess_node,
        "anytls": parse_anytls_node,
        "vless": parse_vless_node,
        "trojan": parse_trojan_node,
        "hysteria2": parse_hysteria2_node,
        "hy2": parse_hysteria2_node,
        "ss": parse_ss_node,
    }
    parser = parsers.get(scheme)
    if parser is None:
        return None
    try:
        return parser(link)
    except Exception as e:
        print(f"解析节点失败 ({scheme}): {e}")
        return None


def parse_vmess_node(link):
    data = parse_vmess(link)
    if not data:
        return None
    server = str(data.get("add", "")).strip()
    port = int(str(data.get("port", "0")))
    uuid = str(data.get("id", "")).strip()
    if not (server and port and uuid):
        return None

    proxy = {
        "name": str(data.get("ps") or f"vmess-{server}").strip(),
        "type": "vmess",
        "server": server,
        "port": port,
        "uuid": uuid,
        "alterId": int(str(data.get("aid") or 0)),
        "cipher": str(data.get("scy") or "auto"),
        "udp": True,
    }
    if str(data.get("tls") or "").lower() in ("tls", "reality"):
        proxy["tls"] = True
    if data.get("sni"):
        proxy["servername"] = str(data["sni"])
    if data.get("fp"):
        proxy["client-fingerprint"] = str(data["fp"])
    if data.get("alpn"):
        proxy["alpn"] = split_alpn(str(data["alpn"]))
    if data.get("insecure") and truthy(data["insecure"]):
        proxy["skip-cert-verify"] = True

    network = str(data.get("net") or "tcp").lower()
    proxy["network"] = network
    if network == "ws":
        ws_opts = {"path": str(data.get("path") or "/")}
        if data.get("host"):
            ws_opts["headers"] = {"Host": str(data["host"])}
        proxy["ws-opts"] = ws_opts
    elif network == "grpc":
        proxy["grpc-opts"] = {"grpc-service-name": str(data.get("path") or "")}
    return proxy


def parse_anytls_node(link):
    query, host, port, name, userinfo = split_uri(link)
    password = urllib.parse.unquote(userinfo)
    if not (host and port and password):
        return None
    proxy = {
        "name": name or f"anytls-{host}",
        "type": "anytls",
        "server": host,
        "port": port,
        "password": password,
        "udp": True,
        "sni": query.get("sni") or host,
    }
    if truthy(query.get("insecure")) or truthy(query.get("allowInsecure")):
        proxy["skip-cert-verify"] = True
    if query.get("alpn"):
        proxy["alpn"] = split_alpn(query["alpn"])
    return proxy


def parse_vless_node(link):
    query, host, port, name, userinfo = split_uri(link)
    uuid = urllib.parse.unquote(userinfo)
    if not (host and port and uuid):
        return None

    proxy = {
        "name": name or f"vless-{host}",
        "type": "vless",
        "server": host,
        "port": port,
        "uuid": uuid,
        "udp": True,
    }
    security = (query.get("security") or "").lower()
    if security in ("tls", "reality", "xtls"):
        proxy["tls"] = True
    if query.get("sni"):
        proxy["servername"] = query["sni"]
    if query.get("fp"):
        proxy["client-fingerprint"] = query["fp"]
    if query.get("flow"):
        proxy["flow"] = query["flow"]
    if query.get("alpn"):
        proxy["alpn"] = split_alpn(query["alpn"])
    if truthy(query.get("allowInsecure")):
        proxy["skip-cert-verify"] = True
    if security == "reality":
        reality = {}
        if query.get("pbk"):
            reality["public-key"] = query["pbk"]
        if query.get("sid"):
            reality["short-id"] = query["sid"]
        if reality:
            proxy["reality-opts"] = reality

    network = (query.get("type") or "tcp").lower()
    proxy["network"] = network
    if network == "ws":
        ws_opts = {"path": query.get("path") or "/"}
        if query.get("host"):
            ws_opts["headers"] = {"Host": query["host"]}
        proxy["ws-opts"] = ws_opts
    elif network == "grpc":
        proxy["grpc-opts"] = {"grpc-service-name": query.get("serviceName") or ""}
    return proxy


def parse_trojan_node(link):
    query, host, port, name, userinfo = split_uri(link)
    password = urllib.parse.unquote(userinfo)
    if not (host and port and password):
        return None

    proxy = {
        "name": name or f"trojan-{host}",
        "type": "trojan",
        "server": host,
        "port": port,
        "password": password,
        "udp": True,
        "sni": query.get("sni") or query.get("peer") or host,
    }
    if truthy(query.get("allowInsecure")) or truthy(query.get("insecure")):
        proxy["skip-cert-verify"] = True
    if (query.get("type") or "").lower() == "ws":
        proxy["network"] = "ws"
        ws_opts = {"path": query.get("path") or "/"}
        if query.get("host"):
            ws_opts["headers"] = {"Host": query["host"]}
        proxy["ws-opts"] = ws_opts
    return proxy


def parse_hysteria2_node(link):
    query, host, port, name, userinfo = split_uri(link)
    password = urllib.parse.unquote(userinfo)
    if not (host and port and password):
        return None

    proxy = {
        "name": name or f"hy2-{host}",
        "type": "hysteria2",
        "server": host,
        "port": port,
        "password": password,
    }
    if query.get("sni"):
        proxy["sni"] = query["sni"]
    if truthy(query.get("insecure")):
        proxy["skip-cert-verify"] = True
    if query.get("obfs"):
        proxy["obfs"] = query["obfs"]
        proxy["obfs-password"] = query.get("obfs-password") or ""
    return proxy


def parse_ss_node(link):
    body = link[len("ss://"):]
    if "#" in body:
        body = body.split("#", 1)[0]
    if "?" in body:
        body = body.split("?", 1)[0]

    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        decoded = b64_decode_any(userinfo)
        method, _, password = decoded.partition(":")
    else:
        decoded = b64_decode_any(body)
        userinfo, _, hostport = decoded.rpartition("@")
        method, _, password = userinfo.partition(":")

    host, _, port = hostport.rpartition(":")
    if not (host and port and method and password):
        return None
    return {
        "name": f"ss-{host}",
        "type": "ss",
        "server": host,
        "port": int(port),
        "cipher": method,
        "password": password,
        "udp": True,
    }


def clean_name(name, fallback=""):
    """清理节点名称：去掉 Markdown 残留（换行、代码块符号等）。"""
    text = urllib.parse.unquote(name or "")
    text = text.replace("\\n", " ")
    text = re.split(r"[\r\n]", text)[0]
    text = re.sub(r"[`<>]", "", text).strip()
    return text[:60] or fallback


def normalize_link_name(link):
    """重写链接的 #fragment 为清理后的名称（fragment 只用于显示）。"""
    if "#" not in link:
        return link
    base, fragment = link.split("#", 1)
    name = clean_name(fragment)
    return f"{base}#{urllib.parse.quote(name)}" if name else base


def ip_family(host):
    """返回 ipv4 / ipv6 / domain，用于节点命名。"""
    for family, label in ((socket.AF_INET6, "ipv6"), (socket.AF_INET, "ipv4")):
        try:
            socket.inet_pton(family, host)
            return label
        except OSError:
            continue
    try:
        families = {info[0] for info in socket.getaddrinfo(host, None)}
        if socket.AF_INET in families:
            return "ipv4"
        if socket.AF_INET6 in families:
            return "ipv6"
    except OSError:
        pass
    return "domain"


def node_name(proxy):
    """按 协议-传输方式-IP类型 命名，例如 vmess-ws-ipv6 / anytls-tcp-ipv4。"""
    network = str(proxy.get("network") or "tcp").lower()
    return f"{proxy['type']}-{network}-{ip_family(str(proxy['server']))}"


def yaml_scalar(value):
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    # JSON 字符串也是合法的 YAML 双引号标量
    return json.dumps(str(value), ensure_ascii=False)


def to_yaml(value, indent=0):
    """极简 YAML 序列化，只支持 dict/list/标量，够订阅配置使用。"""
    pad = "  " * indent
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                if not item:
                    lines.append(f"{pad}{key}: {'[]' if isinstance(item, list) else '{}'}")
                else:
                    lines.append(f"{pad}{key}:")
                    lines.append(to_yaml(item, indent + 1))
            else:
                lines.append(f"{pad}{key}: {yaml_scalar(item)}")
        return "\n".join(lines)
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, (dict, list)) and item:
                rendered = to_yaml(item, indent + 1).splitlines()
                first = rendered[0][len("  " * (indent + 1)):]
                lines.append(f"{pad}- {first}")
                lines.extend(rendered[1:])
            else:
                lines.append(f"{pad}- {yaml_scalar(item)}")
        return "\n".join(lines)
    return pad + yaml_scalar(value)


def build_clash_config(proxies):
    """生成 FlClash/mihomo 可直接导入的完整配置（含分流规则和自动择点）。"""
    names = [proxy["name"] for proxy in proxies]
    config = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "dns": {
            "enable": True,
            "ipv6": True,
            "enhanced-mode": "fake-ip",
            "fake-ip-range": "198.18.0.1/16",
            "fake-ip-filter": ["*.lan", "*.local"],
            # 国内可用的 DoH，用于解析代理服务器域名
            "nameserver": ["https://223.5.5.5/dns-query", "https://1.12.12.12/dns-query"],
            "proxy-server-nameserver": ["https://223.5.5.5/dns-query"],
        },
        "proxies": proxies,
        "proxy-groups": [
            # 默认使用自动测速选出的最快节点，也可以手动切换
            {
                "name": "PROXY",
                "type": "select",
                "proxies": ["Auto"] + names + ["DIRECT"],
            },
            {
                "name": "Auto",
                "type": "url-test",
                "url": "http://www.gstatic.com/generate_204",
                "interval": 300,
                "tolerance": 50,
                "proxies": names,
            },
        ],
        # 分流规则：广告拦截、局域网/国内直连，其余走代理
        "rules": [
            "GEOSITE,category-ads-all,REJECT",
            "DOMAIN-SUFFIX,local,DIRECT",
            "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
            "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
            "IP-CIDR,100.64.0.0/10,DIRECT,no-resolve",
            "IP-CIDR6,fe80::/10,DIRECT,no-resolve",
            "GEOSITE,cn,DIRECT",
            "GEOIP,CN,DIRECT",
            "MATCH,PROXY",
        ],
    }
    return to_yaml(config) + "\n"


def gather_links(sources):
    """依次抓取源站并提取节点链接。"""
    all_links = []
    for url in sources:
        print(f"正在从以下地址抓取链接:\n{url}\n")
        try:
            content = fetch_page(url)
        except requests.RequestException as e:
            print(f"请求失败: {e}")
            continue
        links = extract_links(content)
        print(f"发现 {len(links)} 条链接")
        all_links.extend(links)
    return all_links


def collect_unique_links(sources, fallback_sources=()):
    """抓取所有源站并合并去重；主源无节点时改用备用源。"""
    all_links = gather_links(sources)
    if not all_links and fallback_sources:
        print("主源没有可用节点，改用备用源...")
        all_links = gather_links(fallback_sources)

    if not all_links:
        return []

    unique_links = advanced_deduplication(all_links)
    unique_links = [normalize_link_name(link) for link in unique_links]
    print("\n--- 提取并去重后的结果 ---")
    print(f"总计保留 {len(unique_links)} 条独立链接:")
    counts = Counter(link.split("://", 1)[0].lower() for link in unique_links)
    print("(" + ", ".join(f"{name}: {num}" for name, num in sorted(counts.items())) + ")")
    print("--------------------------")
    return unique_links


def main():
    unique_links = collect_unique_links(SOURCES, FALLBACK_SOURCES)
    if not unique_links:
        print("没有找到任何有效节点链接。")
        return 1

    # v2ray 系客户端（v2rayN / v2rayNG / Shadowrocket）用的 base64 订阅
    subscription = base64.b64encode("\n".join(unique_links).encode("utf-8")).decode("utf-8")

    # FlClash / mihomo 用的 Clash YAML 订阅
    clash_proxies = []
    for link in unique_links:
        proxy = parse_node(link)
        if proxy is None:
            print(f"跳过不支持的节点: {link.split('://', 1)[0]}")
            continue
        proxy["name"] = node_name(proxy)
        clash_proxies.append(proxy)

    used_names = set()
    for proxy in clash_proxies:
        base = proxy["name"]
        index = 2
        while proxy["name"] in used_names:
            proxy["name"] = f"{base} {index}"
            index += 1
        used_names.add(proxy["name"])

    try:
        with open("subscription.txt", "w", encoding="utf-8", newline="\n") as f:
            f.write(subscription)
        print("\n成功！v2ray 订阅已写入: subscription.txt")
        if len(subscription) < 200:
            print(f"订阅内容预览: {subscription}")

        if clash_proxies:
            with open("clash.yaml", "w", encoding="utf-8", newline="\n") as f:
                f.write(build_clash_config(clash_proxies))
            print(f"成功！Clash 订阅已写入: clash.yaml（{len(clash_proxies)} 个节点）")
        else:
            print("警告：没有可转换的 Clash 节点，保留旧的 clash.yaml 不变。")
    except IOError as e:
        print(f"\n写入文件时出错: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
