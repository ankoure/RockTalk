from bs4 import BeautifulSoup
import re


def extract_ngmdb_metadata(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    record = {}

    def clean_label(text, label):
        return text.replace(label, "").strip()

    def extract_list_text(label):
        tag = soup.find("li", string=lambda x: x and label in x)
        if tag:
            return clean_label(tag.get_text(strip=True), label)
        return None

    def extract_strong_span(label):
        span = soup.find("span", string=lambda x: x and label in x)
        if span:
            return clean_label(span.get_text(strip=True), label)
        return None

    # Title
    title = extract_strong_span("Title:")
    if title:
        record["title"] = title

    # Authors
    authors = extract_strong_span("Author(s):")
    if authors:
        record["authors"] = [a.strip() for a in authors.split(",")]

    # Publisher
    pub_span = soup.find("span", string=lambda x: x and "Publishing Organization:" in x)
    if pub_span:
        pub_link = pub_span.find("a")
        if pub_link:
            record["publisher"] = pub_link.get_text(strip=True)

    # Series
    series = extract_strong_span("Series and Number:")
    if series:
        record["series"] = series

    # Publication date
    pub_date = extract_list_text("Publication Date:")
    if pub_date:
        year_match = re.search(r"\d{4}", pub_date)
        if year_match:
            record["publication_date"] = int(year_match.group())

    # Map scale
    map_scale = extract_list_text("Map Scale:")
    if map_scale:
        record["map_scale"] = map_scale

    # Cross section
    cross_section = extract_list_text("Cross Section:")
    if cross_section:
        record["cross_section"] = "Yes" in cross_section

    # Downloads

    # External links
    record["external_links"] = []
    link_section = soup.find("div", class_="links_data_section")
    if link_section:
        links = link_section.find_all("a", href=True)
        for link in links:
            href = link["href"]
            label = link.get_text(strip=True)

            if href.startswith("/Geolex"):
                continue

            if href.startswith("/"):
                href = "https://ngmdb.usgs.gov" + href

            if href in ['https://ngmdb.usgs.gov/Info/standards/GeMS/#bk', 'https://ngmdb.usgs.gov/Geolex/search']:
                continue

            # Rather than classifying explicit types.
            # Save url, label to sort later
            record["external_links"].append({
                "label": label,
                "url": href
            })

    return record
