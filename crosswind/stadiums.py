"""Where each game is played and whether weather reaches the field.

Keyed by ESPN venue id. ESPN's own `indoor` flag isn't enough: it doesn't
distinguish retractable roofs, and it lists SoFi's fixed canopy as outdoor.
"""
OPEN, DOME, RETRACTABLE, CANOPY = "open", "dome", "retractable", "canopy"

STADIUMS = {
    # id: (latitude, longitude, roof)
    "3970": (33.5276, -112.2626, RETRACTABLE),  # State Farm Stadium
    "5348": (33.7554, -84.4009, RETRACTABLE),   # Mercedes-Benz Stadium
    "3814": (39.2780, -76.6227, OPEN),          # M&T Bank Stadium
    "11938": (42.7738, -78.7920, OPEN),         # Highmark Stadium (2026)
    "3628": (35.2258, -80.8528, OPEN),          # Bank of America Stadium
    "3933": (41.8623, -87.6167, OPEN),          # Soldier Field
    "3874": (39.0955, -84.5161, OPEN),          # Paycor Stadium
    "3679": (41.5061, -81.6995, OPEN),          # Huntington Bank Field
    "3687": (32.7473, -97.0945, RETRACTABLE),   # AT&T Stadium
    "3937": (39.7439, -105.0201, OPEN),         # Empower Field at Mile High
    "3727": (42.3400, -83.0456, DOME),          # Ford Field
    "3798": (44.5013, -88.0622, OPEN),          # Lambeau Field
    "3891": (29.6847, -95.4107, RETRACTABLE),   # Reliant Stadium
    "3812": (39.7601, -86.1639, RETRACTABLE),   # Lucas Oil Stadium
    "3712": (30.3239, -81.6373, OPEN),          # EverBank Stadium
    "3622": (39.0489, -94.4839, OPEN),          # Arrowhead Stadium
    "6501": (36.0909, -115.1833, DOME),         # Allegiant Stadium
    "7065": (33.9535, -118.3392, CANOPY),       # SoFi Stadium
    "3948": (25.9580, -80.2389, OPEN),          # Hard Rock Stadium
    "5239": (44.9738, -93.2581, DOME),          # U.S. Bank Stadium
    "3738": (42.0909, -71.2643, OPEN),          # Gillette Stadium
    "3493": (29.9511, -90.0812, DOME),          # Caesars Superdome
    "3839": (40.8135, -74.0745, OPEN),          # MetLife Stadium
    "3806": (39.9008, -75.1675, OPEN),          # Lincoln Financial Field
    "3752": (40.4468, -80.0158, OPEN),          # Acrisure Stadium
    "4738": (37.4030, -121.9698, OPEN),         # Levi's Stadium
    "3673": (47.5952, -122.3316, OPEN),         # Lumen Field
    "3886": (27.9759, -82.5033, OPEN),          # Raymond James Stadium
    "3810": (36.1665, -86.7713, OPEN),          # Nissan Stadium
    "3719": (38.9076, -76.8645, OPEN),          # Northwest Stadium
    # 2026 international games
    "9119": (-37.8200, 144.9834, OPEN),         # Melbourne Cricket Ground
    "11931": (-22.9121, -43.2302, OPEN),        # Maracana
    "5534": (51.6043, -0.0662, OPEN),           # Tottenham Hotspur Stadium
    "2455": (51.5560, -0.2796, OPEN),           # Wembley Stadium
    "1781": (48.9245, 2.3602, OPEN),            # Stade de France
    "1353": (40.4531, -3.6883, RETRACTABLE),    # Santiago Bernabeu
    "11930": (48.2188, 11.6247, OPEN),          # Munich
    "8219": (19.3029, -99.1505, OPEN),          # Estadio Banorte
}

# The airport weather station used for each open-air US stadium. The scoring
# model was fitted to readings from these stations, and games that have
# started show them instead of a forecast.
AIRPORTS = {
    "3814": "BWI",
    "11938": "BUF",
    "3628": "CLT",
    "3933": "MDW",
    "3874": "LUK",
    "3679": "BKL",
    "3937": "APA",
    "3798": "GRB",
    "3712": "CRG",
    "3622": "MKC",
    "3948": "OPF",
    "3738": "OWD",
    "3839": "TEB",
    "3806": "PHL",
    "3752": "PIT",
    "4738": "SJC",
    "3673": "BFI",
    "3886": "TPA",
    "3810": "BNA",
    "3719": "DCA",
}
