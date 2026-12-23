"""Old prices in today's money, from Ireland's consumer prices.

The figures are the World Bank's "Consumer price index (2010 = 100)" for
Ireland (series FP.CPI.TOTL), as published on 16 Dec 2026. "Today" is the
latest year in the table, so add each new year's figure when it comes out."""

CPI = {
    1960: 5.074, 1961: 5.214, 1962: 5.437, 1963: 5.570, 1964: 5.944, 1965: 6.241, 1966: 6.431, 1967: 6.636,
    1968: 6.947, 1969: 7.462, 1970: 8.074, 1971: 8.798, 1972: 9.555, 1973: 10.646, 1974: 12.453, 1975: 15.053,
    1976: 17.760, 1977: 20.153, 1978: 21.707, 1979: 24.593, 1980: 29.057, 1981: 34.977, 1982: 40.975, 1983: 45.256,
    1984: 49.171, 1985: 51.824, 1986: 53.807, 1987: 55.507, 1988: 56.692, 1989: 59.010, 1990: 60.968, 1991: 62.926,
    1992: 64.857, 1993: 65.810, 1994: 67.330, 1995: 69.030, 1996: 70.241, 1997: 71.308, 1998: 73.025, 1999: 74.215,
    2000: 78.344, 2001: 82.157, 2002: 85.960, 2003: 88.961, 2004: 90.900, 2005: 93.133, 2006: 96.798, 2007: 101.527,
    2008: 105.625, 2009: 100.927, 2010: 100.000, 2011: 102.549, 2012: 104.287, 2013: 104.824, 2014: 105.024,
    2015: 104.677, 2016: 104.698, 2017: 105.077, 2018: 105.572, 2019: 106.562, 2020: 106.214, 2021: 108.700,
    2022: 117.211, 2023: 124.594, 2024: 127.228, 2025: 130.040,
}
LATEST = max(CPI)


def todays_money(amount, year):
    """What `amount` in `year` comes to at the latest year's prices, or None
    when the year is not in the table or is no earlier than the latest."""
    if not isinstance(amount, (int, float)) or year not in CPI or year >= LATEST:
        return None
    return amount * CPI[LATEST] / CPI[year]
