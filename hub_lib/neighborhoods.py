"""Classify hub events using a fixed registry, venue landmarks and coordinates."""

import re
import unicodedata

NEIGHBORHOODS = (
    {"id": "arts-district", "label": "Arts District & Downtown"},
    {"id": "scotts-addition", "label": "Scott's Addition"},
    {"id": "the-fan", "label": "The Fan"},
    {"id": "museum-district", "label": "Museum District"},
    {"id": "carytown", "label": "Carytown"},
    {"id": "manchester", "label": "Manchester"},
    {"id": "shockoe", "label": "Shockoe Bottom & Slip"},
    {"id": "church-hill", "label": "Church Hill & East End"},
    {"id": "northside", "label": "Northside & Lakeside"},
    {"id": "near-west-end", "label": "Near West End"},
    {"id": "southside", "label": "Southside & Forest Hill"},
    {"id": "greater-rva", "label": "Greater RVA"},
)
NEIGHBORHOOD_IDS = tuple(neighborhood["id"] for neighborhood in NEIGHBORHOODS)

_STREET_WORDS = {
    "street": "st", "avenue": "ave", "boulevard": "blvd", "road": "rd",
    "lane": "ln", "drive": "dr", "north": "n", "south": "s",
    "east": "e", "west": "w",
}
_LANDMARKS = {
    "arts-district": (
        ("200 w marshall st", "gallery5", "gallery 5"),
        ("1609 w broad st", "firehouse theatre", "firehouse theater"),
        ("8 w broad st", "coalition theater", "coalition theatre"),
        ("601 w broad st", "ica", "institute for contemporary art"),
        ("319 w broad st", "1708 gallery"),
        ("401 e grace st", "sandman", "sandman comedy club"),
        ("308 e grace st", "godfreys"),
        ("309 e broad st", "ember", "ember music hall"),
        ("300 e broad st", "basement", "the basement"),
        ("403 n 3rd st", "greater richmond convention center"),
    ),
    "scotts-addition": (
        ("3110 w leigh st", "strangeways brewing", "strangeways brewing scotts addition"),
        ("1509b belleville st", "veil brewing", "the veil brewing co scotts addition"),
        ("4811 bethlehem rd", "blue bee cider"),
        ("2410 ownby ln", "hardywood", "hardywood park craft brewery"),
        ("1300 altamont ave", "richmond triangle players"),
    ),
    "museum-district": (
        ("200 n arthur ashe blvd", "vmfa", "virginia museum of fine arts", "vmfa studio school"),
        ("3000 cutshaw ave", "host of sparrows"),
    ),
    "the-fan": (
        ("1812 w main st", "visarts", "visual arts center of richmond"),
        ("1 n lombardy st", "small friend", "small friend records books"),
    ),
    "carytown": (
        ("2908 w cary st", "byrd theatre", "the byrd theatre"),
        ("2913 w cary st", "shelf life books"),
        ("3108 w cary st", "reveler", "reveler experiences"),
        ("3166 w cary st", "babes of carytown"),
    ),
    "manchester": (
        ("212 w 6th st", "basic city", "basic city beer co southside"),
        ("1800 decatur st", "crescent collective"),
        ("109 w 15th st", "studio two three", "studio 23"),
        ("320 hull st", "art works", "art works inc"),
    ),
    "shockoe": (
        ("1914 e main st", "poe museum", "the poe museum"),
        ("1312 e cary st", "fountain bookstore"),
        ("110 n 18th st", "dreamhaus", "dreamhaus rva"),
        ("117 n 18th st", "fallout", "fallout rva"),
        ("2113 e main st", "grandstaff stein"),
    ),
    "northside": (("322 w brookland park blvd", "scrap rva"),),
}
_STREET_NEIGHBORHOODS = {
    street: slug
    for slug, venues in _LANDMARKS.items()
    for street, *_ in venues
}
_VENUE_NEIGHBORHOODS = {
    name: slug
    for slug, venues in _LANDMARKS.items()
    for _, *names in venues
    for name in names
}

# Approximate arts-hub areas, using Richmond's river, streets and highways
# as dividers. Adjacent polygons share vertices in (latitude, longitude).
# City reference: https://data.richmondgov.com/d/e9k6-65id
_WEST_RIVER = (
    (37.555, -77.530), (37.553, -77.520), (37.539, -77.497),
    (37.532, -77.4838), (37.5295, -77.4694),
)
_FAN_RIVER = (_WEST_RIVER[-1], (37.531, -77.458), (37.5324, -77.4497))
_DOWNTOWN_RIVER = (_FAN_RIVER[-1], (37.5317, -77.4431), (37.5293, -77.4341))
_SHOCKOE_RIVER = (_DOWNTOWN_RIVER[-1], (37.5281, -77.4292), (37.5248, -77.4228))
_EAST_RIVER = (
    _SHOCKOE_RIVER[-1], (37.521, -77.416), (37.519, -77.409),
    (37.509, -77.401), (37.503, -77.390),
)

_BELVIDERE = ((37.557, -77.4415), (37.549, -77.4475), _DOWNTOWN_RIVER[0])
_BOULEVARD = ((37.5627, -77.470), (37.5536, -77.475), (37.5489, -77.478))
_BROAD_AT_I195 = (37.5685, -77.4845)
_FOURTEENTH_STREET = (37.535, -77.4315)
_CARYTOWN_NORTHWEST = (37.5588, -77.4875)
_CARYTOWN_SOUTHWEST = (37.5524, -77.4887)
_SCOTTS_ADDITION_NORTH = ((37.577, -77.480), (37.572, -77.4645))
_DOWNTOWN_I95 = (_BELVIDERE[0], (37.553, -77.432), (37.548, -77.429), (37.540, -77.429))
_SHOCKOE_NORTH = (
    _DOWNTOWN_I95[-1], (37.536, -77.422),
)
_MANCHESTER_WEST_SOUTH = (
    _DOWNTOWN_RIVER[0], (37.5215, -77.4538), (37.510, -77.450),
    (37.508, -77.436), (37.514, -77.423), _SHOCKOE_RIVER[1],
)
_NORTHWEST_I64 = (37.583, -77.530)
_NORTHEAST_I64 = (37.558, -77.390)

# Canonical order also determines which neighborhood owns a point on a shared edge.
_CITY_POLYGONS = {
    "arts-district": (
        *_DOWNTOWN_I95, _FOURTEENTH_STREET, *_DOWNTOWN_RIVER[::-1], _BELVIDERE[1],
    ),
    "scotts-addition": (_BROAD_AT_I195, *_SCOTTS_ADDITION_NORTH, _BOULEVARD[0]),
    "the-fan": (
        _SCOTTS_ADDITION_NORTH[-1], *_BELVIDERE, *_FAN_RIVER[-2::-1], *_BOULEVARD[::-1],
    ),
    "museum-district": (
        _BROAD_AT_I195, *_BOULEVARD[:2], _CARYTOWN_NORTHWEST,
    ),
    "carytown": (
        _CARYTOWN_NORTHWEST, *_BOULEVARD[1:], _CARYTOWN_SOUTHWEST,
    ),
    "manchester": (
        *_MANCHESTER_WEST_SOUTH, _SHOCKOE_RIVER[0], _DOWNTOWN_RIVER[1],
    ),
    "shockoe": (
        *_SHOCKOE_NORTH, *_SHOCKOE_RIVER[::-1], _FOURTEENTH_STREET,
    ),
    "church-hill": (
        _DOWNTOWN_I95[-2], _NORTHEAST_I64, *_EAST_RIVER[::-1],
        _SHOCKOE_NORTH[-1], _DOWNTOWN_I95[-1],
    ),
    "northside": (
        (37.600, -77.530), (37.600, -77.390), _NORTHEAST_I64,
        *_DOWNTOWN_I95[-2::-1], *_SCOTTS_ADDITION_NORTH[::-1], _NORTHWEST_I64,
    ),
    "near-west-end": (
        _NORTHWEST_I64, _SCOTTS_ADDITION_NORTH[0], _BROAD_AT_I195,
        _CARYTOWN_NORTHWEST, _CARYTOWN_SOUTHWEST, _BOULEVARD[-1], *_WEST_RIVER[::-1],
    ),
    "southside": (
        *_WEST_RIVER, *_FAN_RIVER[1:], *_MANCHESTER_WEST_SOUTH[1:],
        _SHOCKOE_RIVER[-1], *_EAST_RIVER[1:], (37.490, -77.390), (37.490, -77.530),
    ),
}

_TEXT_NEIGHBORHOODS = (
    (re.compile(r"\bscotts?\s+addition\b"), "scotts-addition"),
    (re.compile(r"\bcarytown\b"), "carytown"),
    (re.compile(r"\bshockoe\b"), "shockoe"),
    (re.compile(r"\bmanchester\b"), "manchester"),
    (re.compile(r"\bchurch\s+hill\b"), "church-hill"),
    (re.compile(r"\bthe\s+fan\b"), "the-fan"),
    (re.compile(r"\b(?:arts\s+district|jackson\s+ward)\b"), "arts-district"),
    (re.compile(r"\bmuseum\s+district\b"), "museum-district"),
    (re.compile(r"\bbrookland\s+park\b"), "northside"),
    (re.compile(r"\bforest\s+hill\b"), "southside"),
)
_OUTER_RVA = re.compile(
    r"\b(?:henrico|glen\s+allen|short\s+pump|midlothian|chesterfield|mechanicsville|"
    r"ashland|bon\s+air|sandston|petersburg|chester|colonial\s+heights|"
    r"23060|23112|23113|23114|23226|23228|23229|23233|23235|23236|23238|23294)\b"
)
_EDGE_EPSILON = 1e-9


def _street_key(street):
    words = street.lower().replace(".", " ").split()
    return " ".join(_STREET_WORDS.get(word, word) for word in words)


def _venue_name(location):
    decomposed = unicodedata.normalize("NFKD", location.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", re.sub(r"['’]", "", plain)))


def _venue_coordinates(event, venues):
    key = event.get("venueKey")
    venue = (venues or {}).get(key) if isinstance(key, str) and key else None
    if not isinstance(venue, dict):
        return None
    lat, lng = venue.get("lat"), venue.get("lng")
    if (type(lat) in (int, float) and -90 <= lat <= 90
            and type(lng) in (int, float) and -180 <= lng <= 180):
        return lat, lng
    return None


def _point_on_segment(point, start, end):
    lat, lng = point
    a_lat, a_lng = start
    b_lat, b_lng = end
    if not (min(a_lat, b_lat) - _EDGE_EPSILON <= lat <= max(a_lat, b_lat) + _EDGE_EPSILON
            and min(a_lng, b_lng) - _EDGE_EPSILON <= lng <= max(a_lng, b_lng) + _EDGE_EPSILON):
        return False
    d_lat, d_lng = b_lat - a_lat, b_lng - a_lng
    cross = (lat - a_lat) * d_lng - (lng - a_lng) * d_lat
    return abs(cross) <= _EDGE_EPSILON * max(abs(d_lat), abs(d_lng))


def _in_polygon(point, polygon):
    lat, lng = point
    inside = False
    start = polygon[-1]
    for end in polygon:
        if _point_on_segment(point, start, end):
            return True
        a_lat, a_lng = start
        b_lat, b_lng = end
        if (a_lat > lat) != (b_lat > lat):
            crossing = a_lng + (lat - a_lat) * (b_lng - a_lng) / (b_lat - a_lat)
            if lng < crossing:
                inside = not inside
        start = end
    return inside


def classify_neighborhood(event: dict, venues: dict | None = None) -> str:
    """Return the canonical neighborhood slug, or an empty string if unknown."""
    override = event.get("neighborhood")
    if isinstance(override, str) and override in NEIGHBORHOOD_IDS:
        return override

    address, location = event.get("address"), event.get("location")
    address = address if isinstance(address, str) else ""
    location = location if isinstance(location, str) else ""
    street = address.partition(",")[0]
    landmark = _STREET_NEIGHBORHOODS.get(_street_key(street)) or _VENUE_NEIGHBORHOODS.get(_venue_name(location))
    if landmark:
        return landmark

    # A geocoder may return a city centroid for an address without a street number.
    point = _venue_coordinates(event, venues) if re.search(r"\d", street) else None
    if point:
        for slug, polygon in _CITY_POLYGONS.items():
            if _in_polygon(point, polygon):
                return slug

    text = re.sub(r"['’]", "", f"{address} {location}".lower())
    for pattern, slug in _TEXT_NEIGHBORHOODS:
        if pattern.search(text):
            return slug
    if _OUTER_RVA.search(text):
        return "greater-rva"

    if point:
        lat, lng = point
        if 37.25 <= lat <= 37.80 and -77.75 <= lng <= -77.15:
            return "greater-rva"
    return ""
