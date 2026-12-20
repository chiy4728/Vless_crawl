import base64
import html
import json
import re
import sys
from collections import Counter

import requests

# Windows 控制台默认不是 UTF-8，避免打印中文时报错
if hasattr(sys.stdout, "reconfigure") and (sys.stdout.encoding or "").lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 抓取源，可添加多个地址，结果会合并去重
SOURCES = [
    "https://alvin9999.com/v2ray%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7/",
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


def decode_cfemail(value):
    """还原 Cloudflare 的 data-cfemail 混淆（第一个字节是异或密钥）。"""
    data = bytes.fromhex(value)
    if not data:
        return ""
    key = data[0]
    return "".join(chr(byte ^ key) for byte in data[1:])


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


def build_subscription(sources):
    """抓取所有源站，合并去重后返回 base64 订阅内容；没有节点时返回 None。"""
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

    if not all_links:
        print("没有找到任何有效节点链接。")
        return None

    unique_links = advanced_deduplication(all_links)

    print("\n--- 提取并去重后的结果 ---")
    print(f"总计保留 {len(unique_links)} 条独立链接:")
    counts = Counter(link.split("://", 1)[0].lower() for link in unique_links)
    print("(" + ", ".join(f"{name}: {num}" for name, num in sorted(counts.items())) + ")")
    print("--------------------------")

    # 标准 base64（不是 urlsafe），兼容 v2rayN / v2rayNG / Shadowrocket 等客户端
    combined_links_str = "\n".join(unique_links)
    return base64.b64encode(combined_links_str.encode("utf-8")).decode("utf-8")


if __name__ == "__main__":
    result = build_subscription(SOURCES)

    if not result:
        sys.exit(1)

    try:
        with open("subscription.txt", "w", encoding="utf-8") as f:
            f.write(result)
        print("\n成功！订阅链接已写入文件: subscription.txt")
        if len(result) < 200:
            print(f"订阅内容预览: {result}")
        else:
            print("订阅内容较长，请查看文件。")
    except IOError as e:
        print(f"\n写入文件时出错: {e}")
        sys.exit(1)
