from bs4 import BeautifulSoup
import requests


def extract_azgs_metadata(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    pub_json = {}

    # Get all Dataset data
    datasets = []
    file_list = soup.find('div', class_='file-list')
    if file_list:
        file_list_tags = file_list.find_all('div', class_=['file-wrapper row', 'file-wrapper row hidden-file'])
        for tag in file_list_tags:
            dataset_json = {}
            word_breaks = tag.find_all('div', class_='word-break')
            dataset_json["name"] = word_breaks[0].get_text(strip=True)
            dataset_json["size"] = word_breaks[1].get_text(strip=True)
            dataset_json["format"] = word_breaks[2].get_text(strip=True)
            dataset_json["description"] = word_breaks[3].get_text(strip=True)

            downloads = tag.find_all('a')
            for a_tag in downloads:
                if a_tag.get_text(strip=True).lower() == 'download':
                    dataset_json["download"] = a_tag["href"]

            datasets.append(dataset_json)
    pub_json['datasets'] = datasets

    # Authors
    author_div = soup.find('div', class_='simple-item-view-dc.contributor.author item-page-field-wrapper table')
    author_spans = author_div.find_all('a')
    authors = [author.get_text(strip=True) for author in author_spans]
    pub_json['authors'] = authors

    # Citations
    citation_div = soup.find('div', class_="simple-item-view-dc.identifier.citation item-page-field-wrapper table")
    citation_spans = citation_div.find_all('span')
    citations = [citation.get_text(strip=True) for citation in citation_spans]
    pub_json['citations'] = citations

    # Descriptions
    description_div = soup.find('div', class_="simple-item-view-dc.description item-page-field-wrapper table")
    description_spans = description_div.find_all('span')
    description = [description.get_text(strip=True) for description in description_spans]
    pub_json['descriptions'] = description

    # Rights
    rights_div = soup.find('div', class_="simple-item-view-dc.rights item-page-field-wrapper table")
    rights_spans = rights_div.find_all('span')
    rights = [rights_span.get_text(strip=True) for rights_span in rights_spans]
    pub_json['rights'] = rights

    # Series/Report no.
    series_report_number_div = soup.find('div', class_="simple-item-view-dc.relation.ispartofseries item-page-field-wrapper table")
    series_report_number_spans = series_report_number_div.find_all('span')
    series_report_numbers = [series_report_number.get_text(strip=True) for series_report_number in series_report_number_spans]
    pub_json['series_report_numbers'] = series_report_numbers

    # Additional Links
    additional_links_div = soup.find('div', class_="simple-item-view-dc.relation.url(link) item-page-field-wrapper table")
    additional_links_spans = additional_links_div.find_all('span')
    additional_links = [additional_link.get_text(strip=True) for additional_link in additional_links_spans]
    pub_json['additional_links'] = additional_links

    # Issue Dates
    issue_dates_div = soup.find('div', class_="simple-item-view-dc.date.issued(date) item-page-field-wrapper table")
    issue_dates_spans = issue_dates_div.find_all('span')
    issue_dates = [issue_date.get_text(strip=True) for issue_date in issue_dates_spans]
    pub_json['issue_dates'] = issue_dates

    return pub_json
