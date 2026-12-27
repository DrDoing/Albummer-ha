"""Find nearby named settlements locally using the GeoNames cities500 dataset."""
from bisect import bisect_left, bisect_right
from functools import lru_cache
from math import asin, cos, degrees, radians, sin, sqrt


@lru_cache(maxsize=1)
def settlements():
    from geonamescache import GeonamesCache
    data = GeonamesCache(min_city_population=500)
    rows = sorted((p['latitude'], p['longitude'], p['name'], p['countrycode'])
                  for p in data.get_cities().values())
    return [p[0] for p in rows], rows


@lru_cache(maxsize=8192)
def nearby_name(lat, lon):
    latitudes, rows = settlements()
    def distance(row):
        y, x = row[:2]
        return (sin(radians(y-lat)/2)**2 +
                cos(radians(lat))*cos(radians(y))*sin(radians(x-lon)/2)**2)
    # A settlement beyond this latitude band cannot beat our initial candidate.
    i = min(bisect_left(latitudes, lat), len(rows)-1)
    near = rows[max(0, i-64):i+65]
    radius = degrees(2*asin(sqrt(min(1, min(map(distance, near)))))) + 1e-8
    candidates = rows[bisect_left(latitudes, lat-radius):bisect_right(latitudes, lat+radius)]
    best = min(candidates, key=distance)
    km = 12742 * asin(sqrt(min(1, distance(best))))
    distance_text = f'{km:.1f}'.replace('.', ',')
    return f'{best[2]} ({best[3]}), {distance_text} km'
