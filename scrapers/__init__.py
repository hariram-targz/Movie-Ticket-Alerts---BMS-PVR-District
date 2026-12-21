# scrapers/__init__.py
from scrapers import bookmyshow, district, pvr

SCRAPERS = {
    "pvr": pvr.fetch_shows,
    "district": district.fetch_shows,
    "bookmyshow": bookmyshow.fetch_shows,
}
