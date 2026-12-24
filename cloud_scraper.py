import os
import re
import html
import urllib.parse
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PAGES_FILE = os.path.join(BASE_DIR, "pages.txt")


def load_pages():
    if not os.path.exists(PAGES_FILE):
        return []
    with open(PAGES_FILE, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]


def get_ad_age_seconds(time_str: str) -> float:
    if not time_str or time_str == "N/A":
        return float("inf")
    t = time_str.lower()
    if any(k in t for k in ["just now", "vừa xong"]):
        return 0
    m_min = re.search(r"(\d+)\s*(?:min|mins|phút)", t)
    if m_min:
        return int(m_min.group(1)) * 60
    m_hr = re.search(r"(\d+)\s*(?:hr|hrs|giờ)", t)
    if m_hr:
        return int(m_hr.group(1)) * 3600
    if any(k in t for k in ["hôm nay", "today"]):
        return 12 * 3600

    now = datetime.now(timezone.utc)
    for fmt in ("%d %b %Y", "%b %d, %Y", "%d %B %Y", "%B %d, %Y"):
        try:
            dt = datetime.strptime(time_str.strip(), fmt).replace(tzinfo=timezone.utc)
            return max(0.0, (now - dt).total_seconds())
        except ValueError:
            continue

    m_vn = re.search(r"(\d{1,2})\s+tháng\s+(\d{1,2}),?\s+(\d{4})", t)
    if m_vn:
        try:
            dt = datetime(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1)), tzinfo=timezone.utc)
            return max(0.0, (now - dt).total_seconds())
        except ValueError:
            pass

    return 999999.0


def is_within_24h(time_str: str) -> bool:
    if not time_str:
        return False
    t = time_str.lower()
    if any(k in t for k in ["hr", "hrs", "giờ", "phút", "min", "mins", "just now", "vừa xong", "hôm nay", "today"]):
        return True

    # Parse date like "22 Dec 2026" or "Dec 22, 2026" or "22 tháng 12, 2026"
    now = datetime.now(timezone.utc)
    for fmt in ("%d %b %Y", "%b %d, %Y", "%d %B %Y", "%B %d, %Y"):
        try:
            dt = datetime.strptime(time_str.strip(), fmt).replace(tzinfo=timezone.utc)
            return (now - dt).total_seconds() <= 86400 * 1.5
        except ValueError:
            continue

    m_vn = re.search(r"(\d{1,2})\s+tháng\s+(\d{1,2}),?\s+(\d{4})", t)
    if m_vn:
        try:
            dt = datetime(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1)), tzinfo=timezone.utc)
            return (now - dt).total_seconds() <= 86400 * 1.5
        except ValueError:
            pass

    return False


def scrape_page_ads(page, page_name: str):
    encoded = urllib.parse.quote(page_name)
    url = (
        f"https://www.facebook.com/ads/library/?active_status=active"
        f"&ad_type=all&country=ALL&is_targeted_country=false&media_type=all"
        f"&q={encoded}&search_type=keyword_unordered"
        f"&sort_data[mode]=relevancy_monthly_grouped&sort_data[direction]=desc"
    )
    print(f"[*] Đang quét: {page_name}")
    page.goto(url, timeout=60000, wait_until="domcontentloaded")
    try:
        page.wait_for_selector("text=/Started running on|Bắt đầu chạy từ/i", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(2000)

    # Cuộn nhẹ để tải thêm quảng cáo
    for _ in range(2):
        page.mouse.wheel(0, 3000)
        page.wait_for_timeout(1000)

    ads = page.evaluate(
        """() => {
        const results = [];
        const seen = new Set();
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false);
        let node;
        const timeNodes = [];
        while ((node = walker.nextNode())) {
            const txt = (node.nodeValue || "").trim();
            if (/^(Started running on|Bắt đầu chạy từ)/i.test(txt)) {
                if (node.parentElement) timeNodes.push(node.parentElement);
            }
        }

        for (const tNode of timeNodes) {
            let card = tNode;
            let bestCard = null;
            for (let i = 0; i < 16; i++) {
                if (!card.parentElement) break;
                card = card.parentElement;
                const text = card.innerText || "";
                const hasId = text.includes("Library ID:") || text.includes("ID thư viện:");
                const hasMedia = !!(card.querySelector("video") || card.querySelector("img[src*='scontent'], img[src*='fbcdn']"));
                const hasDetailsBtn = text.includes("See ad details") || text.includes("Xem chi tiết quảng cáo");
                if (hasId && (hasMedia || hasDetailsBtn)) {
                    bestCard = card;
                    if (hasMedia) break;
                }
            }
            card = bestCard || card;
            if (!card) continue;
            const fullText = card.innerText || "";
            const idMatch = fullText.match(/(?:Library ID:|ID thư viện:)\\s*(\\d+)/i);
            const adId = idMatch ? idMatch[1] : fullText.slice(0, 80);
            if (seen.has(adId)) continue;
            seen.add(adId);

            const timeMatch = fullText.match(/(?:Started running on|Bắt đầu chạy từ)\\s+([^\\n]+)/i);
            const timeStr = timeMatch ? timeMatch[1].trim() : "N/A";

            // Extract video or image
            const video = card.querySelector("video");
            const img = card.querySelector("img[src*='scontent'], img[src*='fbcdn']");
            const isVideo = !!video;
            const mediaUrl = video ? (video.src || "") : (img ? (img.src || "") : "");
            const thumbUrl = video ? (video.poster || (img ? img.src : "")) : (img ? img.src : "");

            // Extract external link
            let link = "N/A";
            const anchors = card.querySelectorAll("a[href]");
            for (const a of anchors) {
                const href = a.href || "";
                if (href.includes("l.facebook.com/l.php?u=")) {
                    try {
                        const u = new URL(href).searchParams.get("u");
                        if (u) { link = u; break; }
                    } catch (e) {}
                } else if (href.startsWith("http") && !href.includes("facebook.com")) {
                    link = href;
                    break;
                }
            }

            // Clean content
            const lines = fullText.split("\\n").map(s => s.trim()).filter(Boolean);
            const contentLines = lines.filter(l =>
                !/^(Library ID:|ID thư viện:|Started running on|Bắt đầu chạy từ|See ad details|Xem chi tiết quảng cáo|Active|Hoạt động|Sponsored|Được tài trợ|Low impression count|Platforms|Open Dropdown)/i.test(l)
            );
            const content = contentLines.slice(0, 12).join("\\n");

            results.push({
                time: timeStr,
                content: content || "Không có nội dung văn bản",
                link: link,
                media: mediaUrl,
                thumbnail: thumbUrl,
                is_video: isVideo
            });
        }
        return results;
    }"""
    )

    recent_ads = [ad for ad in ads if is_within_24h(ad["time"])]
    return len(ads), recent_ads


def generate_html(results):
    vn_tz = timezone(timedelta(hours=7))
    now_str = datetime.now(vn_tz).strftime("%H:%M:%S %d/%m/%Y (GMT+7)")

    html_content = f"""<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Bản Xem Trước Sản Phẩm (Ads Preview)</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background: #f0f2f5; margin: 20px; }}
        .header {{ text-align: center; margin-bottom: 30px; }}
        .updated {{ font-size: 13px; color: #65676b; margin-top: 6px; }}
        .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 20px; }}
        .card {{ background: white; border-radius: 12px; padding: 15px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); display: flex; flex-direction: column; }}
        .media-container {{ width: 100%; height: 300px; background: #000; border-radius: 8px; overflow: hidden; margin-bottom: 15px; position: relative; display: flex; align-items: center; justify-content: center; }}
        .media {{ max-width: 100%; max-height: 100%; object-fit: contain; }}
        .section-box {{ background: #f8f9fa; border: 1px solid #e4e6eb; border-radius: 8px; margin-bottom: 12px; overflow: hidden; }}
        .box-header {{ display: flex; justify-content: space-between; align-items: center; background: #e4e6eb; padding: 8px 12px; font-size: 14px; }}
        .box-content {{ padding: 10px 12px; font-size: 14px; color: #1c1e21; white-space: pre-wrap; line-height: 1.5; max-height: 150px; overflow-y: auto; }}
        .box-link {{ padding: 10px 12px; font-size: 14px; word-break: break-all; }}
        .btn {{ display: block; padding: 10px 15px; color: white; text-decoration: none; border-radius: 6px; font-weight: bold; text-align: center; margin-bottom: 10px; cursor: pointer; border: none; font-size: 14px; width: 100%; box-sizing: border-box; }}
        .btn-copy {{ background: #1877f2; color: white; padding: 4px 10px; font-size: 12px; border-radius: 4px; border: none; cursor: pointer; font-weight: bold; width: auto; margin: 0; }}
        .btn-copy:hover {{ background: #166fe5; }}
        .btn-download {{ background: #4CAF50; margin-top: auto; }}
        .btn-download:hover {{ background: #45a049; }}
        .page-info {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; border-bottom: 1px solid #eee; padding-bottom: 10px; gap: 10px; }}
        .page-name {{ font-weight: bold; font-size: 16px; color: #050505; }}
        .time {{ font-size: 13px; color: #e41e3f; font-weight: bold; text-align: right; }}
        .badge {{ position: absolute; top: 10px; left: 10px; background: rgba(0,0,0,0.7); color: white; padding: 4px 8px; border-radius: 4px; font-size: 12px; font-weight: bold; }}
    </style>
    <script>
        function copyText(btn) {{
            let textDiv = btn.parentElement.nextElementSibling;
            let text = textDiv.innerText;
            navigator.clipboard.writeText(text).then(() => {{
                let oldText = btn.innerText;
                btn.innerText = "Đã Copy! ✔";
                btn.style.background = "#4CAF50";
                setTimeout(() => {{
                    btn.innerText = oldText;
                    btn.style.background = "#1877f2";
                }}, 2000);
            }});
        }}
    </script>
</head>
<body>
    <div class="header">
        <h2>📱 Quản Lý Sản Phẩm Tiềm Năng</h2>
        <p>Quảng cáo mới nhất (24h) — Đã sắp xếp mới ra nhất lên đầu.</p>
        <div class="updated">🕒 Cập nhật lần cuối: <strong>{now_str}</strong></div>
        <button onclick="document.querySelectorAll('.empty-card').forEach(el => el.style.display = el.style.display === 'none' ? 'flex' : 'none')" style="margin-top:10px;padding:6px 14px;border:none;border-radius:6px;background:#1877f2;color:#fff;font-weight:bold;cursor:pointer;">👁️ Ẩn/Hiện Page chưa có QC mới</button>
    </div>
    <div class="grid">
"""

    for i, item in enumerate(results):
        page_name = html.escape(item["Page Name"])
        content_escaped = html.escape(item["Nội dung"])

        if item["Link"] == "N/A" and (
            "KHÔNG CÓ cái nào mới" in item["Nội dung"] or "Không tìm thấy" in item["Nội dung"]
        ):
            html_content += f"""
        <div class="card empty-card" id="ad_{i}" style="background: #fff3f3; justify-content: center; align-items: center; text-align: center; min-height: 200px;">
            <h3 style="color: #d32f2f; margin-bottom: 8px;">{page_name}</h3>
            <p style="color: #333;">{content_escaped}</p>
        </div>
"""
            continue

        badge = '<div class="badge">▶ VIDEO</div>' if item.get("Is_Video") else '<div class="badge">📸 ẢNH</div>'
        media_src = item.get("Media") or ""
        thumb_src = item.get("Thumbnail") or ""
        poster_attr = f'poster="{html.escape(thumb_src)}"' if thumb_src else ""

        if item.get("Is_Video") and media_src:
            media_html = f'<video controls preload="none" class="media" {poster_attr} src="{html.escape(media_src)}"></video>'
        elif thumb_src or media_src:
            media_html = f'<img class="media" loading="lazy" src="{html.escape(thumb_src or media_src)}">'
        else:
            media_html = '<div style="color:#aaa;font-size:13px;">Không có media xem trước</div>'

        link_val = item["Link"]
        if link_val != "N/A":
            link_escaped = html.escape(link_val)
            link_section = f"""
            <div class="section-box">
                <div class="box-header">
                    <strong>🔗 Link Sản Phẩm</strong>
                    <button class="btn-copy" onclick="copyText(this)">Copy Link</button>
                </div>
                <div class="box-link"><a href="{link_escaped}" target="_blank" rel="noopener">{link_escaped}</a></div>
            </div>"""
        else:
            link_section = '<div class="section-box"><div class="box-header"><strong>🔗 Link Sản Phẩm</strong></div><div class="box-link">Không có link đích</div></div>'

        dl_href = media_src or thumb_src
        download_btn = (
            f'<a href="{html.escape(dl_href)}" target="_blank" rel="noopener" download class="btn btn-download">⬇️ Click Mở &amp; Tải Media</a>'
            if dl_href
            else ""
        )

        html_content += f"""
        <div class="card" id="ad_{i}">
            <div class="page-info">
                <span class="page-name">{page_name}</span>
                <span class="time">⏱️ {html.escape(item["Thời gian"])}</span>
            </div>
            <div class="media-container">
                {badge}
                {media_html}
            </div>
            <div class="section-box">
                <div class="box-header">
                    <strong>📝 Nội dung quảng cáo</strong>
                    <button class="btn-copy" onclick="copyText(this)">Copy Text</button>
                </div>
                <div class="box-content">{content_escaped}</div>
            </div>
            {link_section}
            {download_btn}
        </div>
"""

    html_content += """
    </div>
</body>
</html>
"""

    for fname in ("index.html", "ads_preview.html"):
        out_path = os.path.join(BASE_DIR, fname)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"[+] Đã xuất: {out_path}")


def main():
    pages = load_pages()
    if not pages:
        print("Không có page nào trong pages.txt")
        return

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = browser.new_context(
            locale="en-US",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        )
        page = context.new_page()

        for page_name in pages:
            try:
                total_ads, recent_ads = scrape_page_ads(page, page_name)
                if recent_ads:
                    for ad in recent_ads[:8]:
                        results.append(
                            {
                                "Page Name": page_name,
                                "Thời gian": ad["time"],
                                "Nội dung": ad["content"],
                                "Link": ad["link"],
                                "Media": ad["media"],
                                "Thumbnail": ad["thumbnail"],
                                "Is_Video": ad["is_video"],
                            }
                        )
                elif total_ads > 0:
                    results.append(
                        {
                            "Page Name": page_name,
                            "Thời gian": "N/A",
                            "Nội dung": f"Đã quét {total_ads} quảng cáo, nhưng KHÔNG CÓ cái nào mới trong 24h qua.",
                            "Link": "N/A",
                            "Media": "",
                            "Thumbnail": "",
                            "Is_Video": False,
                        }
                    )
                else:
                    results.append(
                        {
                            "Page Name": page_name,
                            "Thời gian": "N/A",
                            "Nội dung": "Không tìm thấy quảng cáo đang hoạt động",
                            "Link": "N/A",
                            "Media": "",
                            "Thumbnail": "",
                            "Is_Video": False,
                        }
                    )
            except Exception as e:
                print(f"[!] Lỗi khi quét {page_name}: {e}")
                results.append(
                    {
                        "Page Name": page_name,
                        "Thời gian": "N/A",
                        "Nội dung": "Không tìm thấy quảng cáo đang hoạt động",
                        "Link": "N/A",
                        "Media": "",
                        "Thumbnail": "",
                        "Is_Video": False,
                    }
                )

        browser.close()

    # Sắp xếp quảng cáo mới ra nhất lên đầu, các page không có QC mới xuống dưới
    results.sort(
        key=lambda x: (
            1 if (x["Link"] == "N/A" and ("KHÔNG CÓ cái nào mới" in x["Nội dung"] or "Không tìm thấy" in x["Nội dung"])) else 0,
            get_ad_age_seconds(x["Thời gian"]),
        )
    )

    generate_html(results)


if __name__ == "__main__":
    main()
