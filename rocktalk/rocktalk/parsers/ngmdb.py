from bs4 import BeautifulSoup
import re


# NGMDB-hosted GeMS databases appear as a "GIS data" button, not a link:
#   <button class="gems-download-link" data-aid="2084" data-pid="115930">
# The page's script opens a download form for it. Other pages (Maine's
# digitalmaine.com) link the same download as gems_download.pl?id=<aid>&pid=<pid>.
GEMS_DOWNLOAD_URL = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id={aid}&pid={pid}"

# A record's fact page: the spider's seed, and the source page every link
# script and ingest worker looks records up by.
NGMDB_FACTPAGE_URL = "https://ngmdb.usgs.gov/Prodesc/proddesc_{ngmdb_id}.htm"


def _gems_download_url(button):
    if "gems-download-link" not in (button.get("class") or []):
        return None
    aid, pid = button.get("data-aid", "").strip(), button.get("data-pid", "").strip()
    if not (aid.isdigit() and pid.isdigit()):
        return None
    return GEMS_DOWNLOAD_URL.format(aid=aid, pid=pid)


def extract_ngmdb_metadata(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    record = {}

    # Fact pages render each field as a <strong> label followed by its value
    # inside a shared parent, e.g.
    #   <span class="hung"><strong>Title:</strong>&nbsp;...</span>
    #   <li><strong>Publication Date:</strong>&nbsp;2024</li>
    # The parent has several children, so its `.string` is None; anchor on
    # the <strong> label instead.
    def find_label(label):
        return soup.find("strong", string=lambda s: s and s.strip() == label)

    def field(label):
        strong = find_label(label)
        if not strong:
            return None
        text = strong.parent.get_text(" ", strip=True)
        if text.startswith(label):
            text = text[len(label) :]
        return text.strip() or None

    # Title
    title = field("Title:")
    if title:
        record["title"] = title

    # Authors (kept as the raw string; "Last, F.M." contains a comma, so
    # splitting on commas would separate surnames from initials)
    authors = field("Author(s):")
    if authors:
        record["authors"] = authors

    # Publisher
    pub_strong = find_label("Publishing Organization:")
    if pub_strong:
        pub_link = pub_strong.parent.find("a")
        publisher = (
            pub_link.get_text(strip=True)
            if pub_link
            else field("Publishing Organization:")
        )
        if publisher:
            record["publisher"] = publisher

    # Series
    series = field("Series and Number:")
    if series:
        record["series"] = series

    # Publication date
    pub_date = field("Publication Date:")
    if pub_date:
        year_match = re.search(r"\d{4}", pub_date)
        if year_match:
            record["publication_date"] = int(year_match.group())

    # Map scale
    map_scale = field("Map Scale:")
    if map_scale:
        record["map_scale"] = map_scale

    # Cross section
    cross_section = field("Cross Section:")
    if cross_section:
        record["cross_section"] = "Yes" in cross_section

    # Downloads

    # External links
    record["external_links"] = []
    link_section = soup.find("div", class_="links_data_section")
    if link_section:
        for link in link_section.find_all(["a", "button"]):
            if link.name == "button":
                gems = _gems_download_url(link)
                if gems:
                    record["external_links"].append(
                        {"label": link.get_text(strip=True), "url": gems}
                    )
                continue
            href = link.get("href")
            if not href:
                continue
            label = link.get_text(strip=True)

            if href.startswith("/Geolex"):
                continue

            if href.startswith("/"):
                href = "https://ngmdb.usgs.gov" + href

            if href in [
                "https://ngmdb.usgs.gov/Info/standards/GeMS/#bk",
                "https://ngmdb.usgs.gov/Geolex/search",
            ]:
                continue

            # Rather than classifying explicit types.
            # Save url, label to sort later
            record["external_links"].append({"label": label, "url": href})

    return record
