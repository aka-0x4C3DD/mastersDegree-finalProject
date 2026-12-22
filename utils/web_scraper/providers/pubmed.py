"""
PubMed search provider for medical research
"""
import logging
import re
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

from ..utils import get_common_headers, clean_text
from ..config import get_search_settings
from ..content_extractor import get_pubmed_abstract

logger = logging.getLogger(__name__)

def search_pubmed(query):
    """Search PubMed for medical research papers and information"""
    settings = get_search_settings()
    
    try:
        url = f"https://pubmed.ncbi.nlm.nih.gov/?term={quote_plus(query)}"
        headers = get_common_headers()
        
        response = requests.get(url, headers=headers, timeout=settings['timeout_seconds'])
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, 'html.parser')
            results = []
            
            # Extract search results
            for result in soup.select('.docsum-content')[:settings['max_results']]:
                try:
                    title_elem = result.select_one('.docsum-title')
                    if title_elem is None:
                        continue
                    article_id = result.get('data-article-id', '')
                    if not article_id:
                        match = re.fullmatch(r"/([0-9]{1,12})/?", title_elem.get('href', ''))
                        article_id = match.group(1) if match else ''
                    if re.fullmatch(r"[0-9]{1,12}", article_id):
                        title = title_elem.text.strip()
                        link = f"https://pubmed.ncbi.nlm.nih.gov/{article_id}/"
                        
                        # Try to extract authors and journal info if available
                        authors = result.select_one('.docsum-authors')
                        journal = result.select_one('.docsum-journal-citation')
                        snippet = ""
                        
                        if authors:
                            snippet += authors.text.strip() + ". "
                        if journal:
                            snippet += journal.text.strip()
                        
                        excerpt = result.select_one('.full-view-snippet')
                        if excerpt:
                            snippet = clean_text(excerpt.get_text(" ", strip=True))

                        # If we have article ID and detailed content is enabled, try to get abstract
                        if settings['enable_detailed_content']:
                            detailed_content = get_pubmed_abstract(article_id)
                            content = detailed_content if detailed_content else snippet
                        else:
                            content = snippet
                        
                        results.append({
                            "source": link,
                            "title": title,
                            "content": content
                        })
                except Exception as e:
                    logger.error(f"Error extracting PubMed result: {str(e)}")
            
            return results
    except Exception as e:
        logger.error(f"Error during PubMed search: {str(e)}")
    
    return []
