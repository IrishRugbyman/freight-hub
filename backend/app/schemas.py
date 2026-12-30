from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
    """Base for every response model.

    FastAPI serialises every field, defaults included, so in a *response* a field with
    a default is always present. Marking it required in the serialisation schema makes
    ``openapi.json``, and the frontend types generated from it, say exactly that:
    ``eta_method: string | null`` rather than ``eta_method?: string | null``.
    """

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


# ---- AIS live vessel tracker ----


class Vessel(ApiModel):
    mmsi: int
    name: str | None = None
    lat: float
    lon: float
    sog: float | None = None
    cog: float | None = None
    heading: float | None = None
    destination: str | None = None  # harmonised arrival port (route dest leg folded)
    origin: str | None = None  # harmonised origin port when destination encodes a route
    kind: str
    segment: str | None = None
    region: str | None = None
    updated_ts: str
    imo: int | None = None
    draught: float | None = None
    nav_status: int | None = None
    eta: str | None = None
    flag: str | None = None  # country, derived from MMSI MID
    flag_code: str | None = None  # ISO2
    flag_foc: bool = False  # flag of convenience
    flag_shadow: bool = False  # high shadow-fleet activity flag
    stale: bool = False  # dark >STALE_HOURS but within VISIBLE_HOURS
    age_minutes: int | None = None  # minutes since last AIS fix


class MapVessel(ApiModel):
    """The part of a ``Vessel`` the map draws, polled every minute."""

    mmsi: int
    name: str | None = None
    lat: float
    lon: float
    sog: float | None = None
    cog: float | None = None
    heading: float | None = None
    kind: str
    segment: str | None = None
    region: str | None = None
    updated_ts: str
    nav_status: int | None = None
    stale: bool = False


class ReplayShip(ApiModel):
    """One ship's path through the replay, stored as changes only.

    ``f`` holds frame indexes; ``lat``/``lon`` the position from that frame on. A null
    position means the ship was not being heard from that frame on.
    """

    mmsi: int
    name: str | None = None
    kind: str
    segment: str | None = None
    f: list[int]
    lat: list[float | None]
    lon: list[float | None]


class ReplayResponse(ApiModel):
    frames: list[str]  # UTC times of the stored snapshots, oldest first
    ships: list[ReplayShip]


class TrackPoint(ApiModel):
    ts: str
    lat: float
    lon: float
    sog: float | None = None


class ChokepointCount(ApiModel):
    region: str
    bbox: tuple[
        tuple[float, float], tuple[float, float]
    ]  # ((lat_min, lon_min), (lat_max, lon_max))
    total: int
    by_segment: dict[str, int]
    has_coverage: bool = True  # False = no terrestrial AIS receivers feed this basin


class FeedStatus(ApiModel):
    """Honest state of the upstream AIS feed.

    Exists because `last_update` alone cannot distinguish "the feed is fine and
    nothing moved" from "the feed died two days ago". Every vessel query filters
    to VISIBLE_HOURS, so once an outage passes 24h the result set empties and
    `last_update` goes null - the map renders blank with nothing to say why,
    which reads as a broken site rather than an upstream failure. `last_seen` is
    therefore read from live_positions **unfiltered**, so it survives the window
    that hides everything else.
    """

    #: live = fresh within STALE_HOURS; partial = fresh, but most of the usual ships or
    #: regions are silent (2026-12-23: 3 regions of 22 for over 17 hours); stale = within VISIBLE_HOURS but ageing;
    #: down = older than VISIBLE_HOURS, meaning the map is empty by construction;
    #: unknown = the store has no rows at all (a fresh deployment).
    state: str
    #: Most recent position timestamp in the store, ignoring every freshness
    #: filter. This is the number a visitor needs when the map is blank.
    last_seen: str | None = None
    age_minutes: float | None = None
    #: When the hourly check first found the feed partial. Set only when state is "partial".
    partial_since: str | None = None
    stale_hours: float
    visible_hours: float


class Meta(ApiModel):
    kinds: list[str]
    segments: list[str]
    regions: list[str]
    total_tracked: int
    last_update: str | None = None
    feed: FeedStatus | None = None


# ---- Transport-arb routes ----


class RouteResult(ApiModel):
    id: str
    origin: str
    destination: str
    product_class: str
    vessel_class: str
    voyage_days: int
    description: str
    origin_spot: float
    origin_price: float
    dest_spot: float
    dest_fwd: float
    fwd_curve_effect: float
    freight: float
    freight_base: float
    freight_index: str | None = None
    port_cost: float
    finance_cost: float
    insurance_cost: float
    total_cost: float
    gross_margin: float
    net_margin: float
    net_margin_baseline: float = 0.0
    breakeven_freight: float
    status: str
    status_near: str


class FreightIndexInfo(ApiModel):
    """One Baltic tanker index against its 2023-24 mean; scale_factor None = no fixing."""

    series: str
    value: float | None
    baseline: float | None
    scale_factor: float | None
    date: str | None


class ArbMatrixCell(ApiModel):
    origin: str
    destination: str
    net_margin: float | None = None
    status: str | None = None
    voyage_days: int | None = None


class RoutesResponse(ApiModel):
    name: str
    as_of: str
    prices_as_of: str | None = None
    spots: dict[str, float]
    routes: list[RouteResult]
    n_open: int
    n_closed: int
    n_near: int
    hist_series: list[dict]
    freight_indices: list[FreightIndexInfo]
    matrix: list[ArbMatrixCell] = []
    matrix_origins: list[str] = []
    matrix_destinations: list[str] = []


# ---- Freight-dispersion ----


class DispersionStats(ApiModel):
    total_return: float
    ann_return: float
    ann_volatility: float
    sharpe: float
    max_drawdown: float
    n_trades: int
    hit_rate: float
    n_years: float


class DispersionPoint(ApiModel):
    date: str
    value: float


class DispersionResponse(ApiModel):
    name: str
    strategy: str
    stats: DispersionStats
    equity: list[DispersionPoint]
    price_5tc: list[DispersionPoint]
    avg_dispersion: list[DispersionPoint]


class AisDispersionRow(ApiModel):
    date: str
    kind: str
    segment: str
    vessel_count: int
    dispersion_nm: float


# ---- Phase 2 analytics ----


class TransitDay(ApiModel):
    date: str
    direction: str
    kind: str
    count: int


class TransitsResponse(ApiModel):
    chokepoint: str
    days: int
    series: list[TransitDay]
    withheld: bool = False  # counted, but not published: too few of the ships are heard


class CongestionDay(ApiModel):
    date: str
    zone: str
    vessel_count: int
    median_dwell_hours: float | None = None


class CongestionResponse(ApiModel):
    zone: str
    days: int
    series: list[CongestionDay]


class DensityDay(ApiModel):
    date: str
    kind: str
    segment: str
    laden_count: int
    ballast_count: int
    unknown_count: int


class DensityResponse(ApiModel):
    region: str
    days: int
    series: list[DensityDay]


class LadenSegment(ApiModel):
    segment: str
    laden: int
    ballast: int
    unknown: int


class LadenResponse(ApiModel):
    kind: str
    segments: list[LadenSegment]


class AnalyticsZone(ApiModel):
    name: str
    bbox: tuple[
        tuple[float, float], tuple[float, float]
    ]  # ((lat_min, lon_min), (lat_max, lon_max))
    type: str  # 'anchorage' or 'chokepoint'


class AisEvent(ApiModel):
    event_id: str
    type: str  # 'gap', 'loiter', 'sts'
    mmsi: int
    mmsi2: int | None
    start_ts: str
    end_ts: str
    lat: float
    lon: float
    region: str | None
    kind: str | None
    segment: str | None
    details: dict
    vessel_name: str | None = None
    vessel2_name: str | None = None


class EventsResponse(ApiModel):
    events: list[AisEvent]
    total: int


# ---- Phase 6: Fleet Explorer ----


class VoyageEvent(ApiModel):
    type: str  # port_call | transit | reroute | cargo_load | cargo_discharge | sts
    ts: str
    end_ts: str | None = None
    zone: str | None = None
    direction: str | None = None
    laden: bool | None = None
    dwell_hours: float | None = None
    old_destination: str | None = None
    new_destination: str | None = None
    lat: float | None = None
    lon: float | None = None
    kind: str | None = None
    segment: str | None = None
    # cargo transition fields (type = cargo_load / cargo_discharge)
    draught_before: float | None = None
    draught_after: float | None = None
    change_m: float | None = None
    # STS co-participant
    mmsi2: int | None = None
    name2: str | None = None


class VoyagesResponse(ApiModel):
    mmsi: int
    events: list[VoyageEvent]


class VesselStateData(ApiModel):
    mmsi: int
    laden: str | None = None
    last_draught: float | None = None
    max_draught_seen: float | None = None
    updated_ts: str | None = None
    days_at_anchor: float | None = None  # contiguous anchor streak ending now


class PortDestItem(ApiModel):
    destination: str
    count: int
    tankers: int
    bulkers: int


class PortFlowResponse(ApiModel):
    as_of: str
    total_with_dest: int
    ports: list[PortDestItem]


class FleetRow(ApiModel):
    # Registry fields
    imo: int
    ship_name: str | None = None
    flag: str | None = None
    flag_code: str | None = None
    ship_type: str | None = None
    year_built: int | None = None
    gross_tonnage: int | None = None
    dwt: int | None = None
    owner: str | None = None
    ism_manager: str | None = None
    class_society: str | None = None
    pi_club: str | None = None
    detention_rate_pct: float | None = None
    paris_mou: str | None = None
    tokyo_mou: str | None = None
    ship_status: str | None = None
    risk_score: int | None = None
    risk_indicators: list[str] | None = None
    ofac_sanctioned: bool | None = None
    in_registry: bool = True  # False: sanctioned ship without an Equasis page
    # AIS fields. Position, speed and region only when heard in the last 24 h
    live: bool = False  # heard in the last 3 h
    last_heard: str | None = None
    mmsi: int | None = None
    live_name: str | None = None
    lat: float | None = None
    lon: float | None = None
    sog: float | None = None
    region: str | None = None
    kind: str | None = None
    segment: str | None = None


class FleetShip(FleetRow):
    """A row of the fleet list plus what only the ship's card shows."""

    call_sign: str | None = None
    ship_manager: str | None = None
    uscg_targeting: str | None = None
    fetched_ts: str | None = None  # when Equasis was read
    owner_ships: int = 0  # registry ships with the same registered owner, this one included


class OwnerRiskItem(ApiModel):
    owner: str
    vessel_count: int
    avg_risk_score: float
    max_risk_score: int
    high_risk_count: int  # risk_score >= 50
    ofac_count: int
    flags: list[str]


class OwnerRiskResponse(ApiModel):
    as_of: str
    rows: list[OwnerRiskItem]


class SpeedTrendPoint(ApiModel):
    date: str  # YYYY-MM-DD
    avg_sog: float | None
    underway_count: int
    total_count: int


class SpeedTrendResponse(ApiModel):
    kind: str
    segment: str | None
    days: int
    series: list[SpeedTrendPoint]


class FlagRiskRow(ApiModel):
    flag: str
    flag_code: str | None
    vessel_count: int
    avg_risk_score: float
    max_risk_score: int
    high_risk_count: int  # score >= 50
    ofac_count: int
    paris_mou: str | None  # Black / Grey / White / None (most common for this flag)
    tokyo_mou: str | None


class FlagRiskResponse(ApiModel):
    as_of: str
    rows: list[FlagRiskRow]


class FleetFlagRow(ApiModel):
    flag: str
    flag_code: str | None
    vessel_count: int
    length_sum_m: float  # tonnage proxy (sum of length_m)
    is_foc: bool
    is_shadow: bool
    by_segment: dict[str, int]


class FleetFlagsResponse(ApiModel):
    as_of: str
    total_with_flag: int
    total_unresolved: int  # live vessels whose MMSI did not resolve to a flag
    foc_count: int  # vessels under any flag of convenience
    shadow_count: int  # vessels under any high-shadow-activity flag
    rows: list[FleetFlagRow]  # sorted by vessel_count desc


class FlagMismatchRow(ApiModel):
    mmsi: int
    imo: int | None
    name: str | None
    segment: str | None
    mmsi_flag: str  # derived from the MMSI MID
    mmsi_flag_code: str | None
    registry_flag: str  # from the Equasis registry
    registry_flag_code: str | None


class FlagMismatchResponse(ApiModel):
    as_of: str
    rows: list[FlagMismatchRow]


class HighRiskPosition(ApiModel):
    mmsi: int
    imo: int
    lat: float
    lon: float
    name: str | None
    segment: str | None
    kind: str | None
    risk_score: int
    ofac_sanctioned: bool


class HighRiskPositionsResponse(ApiModel):
    as_of: str
    min_risk: int
    rows: list[HighRiskPosition]


class SpeedSegmentRow(ApiModel):
    segment: str
    kind: str
    underway: int  # nav_status 0 (under way using engine)
    anchored: int  # nav_status 1 (at anchor)
    moored: int  # nav_status 5 (moored)
    other: int
    total: int
    avg_sog_underway: float | None  # avg SOG for nav_status=0, SOG > 0.2
    p50_sog: float | None  # median SOG all vessels
    pct_underway: float  # underway / total


class SpeedAnalyticsResponse(ApiModel):
    as_of: str
    total_vessels: int
    rows: list[SpeedSegmentRow]


class RegionUtilRow(ApiModel):
    region: str
    total: int
    underway: int
    anchored: int
    moored: int
    pct_underway: float
    avg_sog: float | None


class RegionUtilResponse(ApiModel):
    as_of: str
    rows: list[RegionUtilRow]


class FleetFacetItem(ApiModel):
    value: str
    count: int


class FleetFacets(ApiModel):
    flags: list[FleetFacetItem]
    class_societies: list[FleetFacetItem]
    pi_clubs: list[FleetFacetItem]
    paris_mou: list[FleetFacetItem]
    tokyo_mou: list[FleetFacetItem]


class FleetSummary(ApiModel):
    total: int
    total_dwt: int | None = None
    avg_age_years: float | None = None
    top_flags: list[FleetFacetItem]
    top_owners: list[FleetFacetItem]


class FleetResponse(ApiModel):
    total: int
    page: int
    page_size: int
    summary: FleetSummary
    rows: list[FleetRow]


class AnchoredVessel(ApiModel):
    mmsi: int
    name: str | None
    zone: str
    kind: str | None
    segment: str | None
    start_ts: str
    dwell_hours: float  # time anchored so far
    laden: str | None  # laden / ballast / unknown from vessel_state
    risk_score: int | None
    ofac: bool


class AnchorageDwellResponse(ApiModel):
    as_of: str
    zone: str
    rows: list[AnchoredVessel]


class CargoTransitionEvent(ApiModel):
    mmsi: int
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    direction: str  # "loading" or "discharging"
    draught_before: float  # median draught in bucket before the step change
    draught_after: float  # median draught in bucket after the step change
    change_m: float  # absolute draught change in metres
    transition_ts: str  # start of the 6h bucket where the step occurred
    lat: float | None  # vessel position at transition
    lon: float | None
    risk_score: int | None
    ofac: bool


class CargoTransitionsResponse(ApiModel):
    as_of: str
    days: int
    min_change: float
    rows: list[CargoTransitionEvent]


class FleetAgeBand(ApiModel):
    age_band: str  # "0-4", "5-9", "10-14", "15-19", "20-24", "25+"
    vessel_count: int
    avg_risk_score: float | None
    high_risk_count: int  # score >= 50
    avg_dwt: float | None


class FleetAgeResponse(ApiModel):
    as_of: str
    reference_year: int
    bands: list[FleetAgeBand]


class SlowSteamerEvent(ApiModel):
    mmsi: int
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    sog: float  # current speed over ground (knots)
    segment_median_sog: float  # median for this segment among underway vessels
    pct_of_median: float  # sog / segment_median_sog * 100
    risk_score: int | None
    ofac: bool


class SlowSteamersResponse(ApiModel):
    as_of: str
    total_fleet_underway: int  # live vessels with sog > 0.5 and not anchored/moored
    rows: list[SlowSteamerEvent]


class FleetUtilizationRow(ApiModel):
    segment: str
    kind: str  # "tanker" | "bulk"
    total: int
    underway_count: int  # sog > 2 and nav_status = 0 or None
    idle_count: int  # sog < 0.5 or nav_status in (1, 5)
    unknown_count: int  # everything else (slow but not confirmed anchored)
    underway_pct: float
    idle_pct: float
    avg_sog_underway: float | None


class FleetUtilizationResponse(ApiModel):
    as_of: str
    total_fleet: int
    rows: list[FleetUtilizationRow]


class TransitRiskEvent(ApiModel):
    mmsi: int
    name: str | None
    imo: int | None
    chokepoint: str
    entered_ts: str
    exited_ts: str | None
    direction: str | None
    kind: str | None
    segment: str | None
    laden: bool | None
    risk_score: int | None
    ofac: bool


class TransitRiskResponse(ApiModel):
    as_of: str
    days: int
    chokepoint: str
    total_transits: int
    enriched: int
    rows: list[TransitRiskEvent]


class StsRiskEvent(ApiModel):
    event_id: str
    start_ts: str
    region: str | None
    kind: str | None
    segment: str | None
    mmsi: int
    mmsi2: int | None
    name: str | None
    name2: str | None
    duration_hours: float | None
    co_location_fixes: int | None
    risk_score: int | None  # mmsi vessel
    risk_score2: int | None  # mmsi2 vessel
    ofac: bool
    ofac2: bool
    max_risk: int  # max(risk_score, risk_score2, 0)


class StsRiskResponse(ApiModel):
    as_of: str
    days: int
    total_events: int
    enriched_events: int  # events where at least one party has a risk score
    rows: list[StsRiskEvent]


class RerouteRiskEvent(ApiModel):
    event_id: str
    start_ts: str
    region: str | None
    kind: str | None
    segment: str | None
    mmsi: int
    name: str | None
    old_destination: str | None
    new_destination: str | None
    fixes_at_old: int | None
    risk_score: int | None
    ofac: bool


class RerouteRiskResponse(ApiModel):
    as_of: str
    days: int
    total_events: int
    rows: list[RerouteRiskEvent]


class FleetKPIs(ApiModel):
    as_of: str
    total_registry: int  # all fetch_ok vessels
    scored: int  # have risk_score
    elevated: int  # risk_score >= 25
    high_risk: int  # risk_score >= 50
    critical: int  # risk_score >= 75
    ofac_count: int  # every sanctioned vessel we know, in the registry or not
    ofac_unregistered: int  # of which without an Equasis page
    avg_risk_score: float | None  # among scored vessels
    pct_scored: float  # scored / total_registry


class RiskEventItem(ApiModel):
    event_id: str
    event_type: str  # "sts" | "reroute"
    event_ts: str
    mmsi: int
    name: str | None
    imo: int | None
    risk_score: int | None
    ofac: bool
    mmsi2: int | None
    name2: str | None
    imo2: int | None
    risk_score2: int | None
    ofac2: bool
    max_risk: int
    region: str | None
    kind: str | None
    segment: str | None
    lat: float | None
    lon: float | None
    old_destination: str | None
    new_destination: str | None


class RiskEventsResponse(ApiModel):
    as_of: str
    min_risk: int
    days: int
    total_high_risk_vessels: int
    rows: list[RiskEventItem]


class MarketSegmentSummary(ApiModel):
    segment: str
    kind: str
    total: int
    laden: int
    ballast: int
    unknown: int
    laden_pct: float
    underway_pct: float


class MarketSummaryResponse(ApiModel):
    as_of: str
    total_fleet: int
    total_laden: int
    laden_tankers: int
    total_ballast: int
    laden_pct: float  # of the vessels whose load state is known
    transits_24h: int  # straits in TRANSITS_WITHHELD excluded
    reroutes_24h: int
    sts_24h: int
    gaps_24h: int
    by_segment: list[MarketSegmentSummary]


class DestinationFlowRow(ApiModel):
    origin_region: str
    destination: str
    segment: str | None
    kind: str | None
    vessel_count: int


class DestinationFlowsResponse(ApiModel):
    as_of: str
    laden_only: bool
    total_laden: int
    rows: list[DestinationFlowRow]


class PortCongestionRow(ApiModel):
    zone: str
    region: str | None
    kind: str | None
    current_vessels: int
    avg_current_dwell_hours: float | None  # hours for open episodes
    baseline_avg_vessels: float | None  # avg simultaneous vessels over history
    baseline_avg_dwell_hours: float | None
    congestion_factor: float  # current_vessels / baseline_avg (or 1.0 if no baseline)


class PortCongestionResponse(ApiModel):
    as_of: str
    days_baseline: int
    rows: list[PortCongestionRow]


class ChokepointCongestionRow(ApiModel):
    chokepoint: str
    kind: str | None
    current_vessels: int
    avg_current_dwell_hours: float | None  # hours for open (in-progress) transits
    baseline_avg_vessels: float | None  # avg simultaneous transiting vessels over history
    baseline_avg_dwell_hours: float | None  # avg completed-transit duration over history
    congestion_factor: float  # current_vessels / baseline_avg (or 1.0 if no baseline)


class ChokepointCongestionResponse(ApiModel):
    as_of: str
    days_baseline: int
    rows: list[ChokepointCongestionRow]


# ---- Phase 34: Anomaly watchlist ----


class AnomalyWatchlistItem(ApiModel):
    mmsi: int
    imo: int | None
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    lat: float | None
    lon: float | None
    sog: float | None
    destination: str | None
    laden: str | None  # laden / ballast / unknown
    total_score: int  # composite behavioral + registry
    behavioral_score: int
    registry_risk: int | None
    ofac: bool
    risk_level: str  # Low / Elevated / High / Critical
    sts_count_7d: int
    reroute_count_7d: int
    signals: list[str]  # human-readable signal descriptions


class AnomalyWatchlistResponse(ApiModel):
    as_of: str
    min_score: int
    total_flagged: int
    rows: list[AnomalyWatchlistItem]


# ---- Phase 33: Per-vessel behavioral risk ----


class VesselBehavioralRisk(ApiModel):
    mmsi: int
    imo: int | None
    sts_count: int  # STS events (either party) in last days
    reroute_count: int  # reroute events in last days
    days: int
    behavioral_score: int  # 0-100 from events alone
    registry_risk: int | None
    ofac: bool
    total_score: int  # 0-100 composite
    risk_level: str  # "Low" | "Elevated" | "High" | "Critical"
    recent_events: list[dict]  # last 5 sts/reroute events as minimal dicts


# ---- Phase 32: Trade Lane Risk Matrix ----


class TradeLaneCell(ApiModel):
    origin_region: str
    dest_region: str
    vessel_count: int
    high_risk_count: int  # behavioral_score >= 50 OR registry_risk >= 50 OR ofac
    laden_count: int


class TradeLaneMatrixResponse(ApiModel):
    as_of: str
    kind: str
    laden_only: bool
    origin_regions: list[str]  # ordered by vessel_count desc
    dest_regions: list[str]  # ordered by vessel_count desc
    cells: list[TradeLaneCell]


# ---- Phase 31: Chokepoint Traffic Heatmap ----


class ChokepointHeatmapCell(ApiModel):
    date: str  # YYYY-MM-DD
    chokepoint: str
    total: int
    tanker: int
    bulk: int


class ChokepointHeatmapResponse(ApiModel):
    as_of: str
    days: int
    kind: str  # "" | "tanker" | "bulk"
    chokepoints: list[str]  # ordered by overall total desc
    cells: list[ChokepointHeatmapCell]


# ---- Phase 30: Vessel Behavioral Risk Leaderboard ----


class VesselRiskRow(ApiModel):
    mmsi: int
    imo: int | None
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    lat: float | None
    lon: float | None
    sts_count: int
    reroute_count: int
    registry_risk: int | None
    ofac: bool
    behavioral_score: int  # 0-100 from event counts alone
    total_score: int  # 0-100 composite (behavioral + registry + ofac bonus)


class VesselRiskResponse(ApiModel):
    as_of: str
    days: int
    top_n: int
    total_candidates: int
    rows: list[VesselRiskRow]


class StsProximityPair(ApiModel):
    mmsi_a: int
    name_a: str | None
    imo_a: int | None
    kind_a: str | None
    segment_a: str | None
    sog_a: float | None
    mmsi_b: int
    name_b: str | None
    imo_b: int | None
    kind_b: str | None
    segment_b: str | None
    sog_b: float | None
    dist_m: float
    lat: float
    lon: float
    region: str | None
    risk_region: bool


class StsProximityResponse(ApiModel):
    as_of: str
    max_dist_m: float
    max_sog: float
    total_pairs: int
    pairs: list[StsProximityPair]


class RegionMomentumRow(ApiModel):
    region: str
    current_total: int
    prev_total: int
    delta: int
    laden_count: int
    ballast_count: int
    laden_ratio_pct: float


class RegionMomentumResponse(ApiModel):
    as_of: str
    hours_back: int
    ocean_only: bool = True
    rows: list[RegionMomentumRow]


class EventRatePoint(ApiModel):
    hour: str
    reroute_count: int
    sts_count: int
    total_count: int


class EventRateTimelineResponse(ApiModel):
    as_of: str
    hours: int
    points: list[EventRatePoint]


class TransitRatePoint(ApiModel):
    hour: str
    chokepoint: str
    count: int
    laden_count: int


class TransitRateTimelineResponse(ApiModel):
    as_of: str
    hours: int
    chokepoints: list[str]
    points: list[TransitRatePoint]


class AnchorageOccupancyPoint(ApiModel):
    hour: str
    zone: str
    vessel_count: int


class AnchorageOccupancyResponse(ApiModel):
    as_of: str
    hours: int
    zones: list[str]
    points: list[AnchorageOccupancyPoint]


class StsOffenderRow(ApiModel):
    mmsi: int
    name: str | None
    imo: int | None
    kind: str | None
    segment: str | None
    region: str | None
    lat: float | None
    lon: float | None
    sog: float | None
    sts_events: int
    as_initiator: int
    as_counterpart: int
    registry_risk: int | None
    ofac: bool


class StsOffendersResponse(ApiModel):
    as_of: str
    days: int
    total_vessels: int
    rows: list[StsOffenderRow]


class FleetHistorySegmentRow(ApiModel):
    kind: str
    segment: str
    count: int
    laden_count: int
    ballast_count: int
    underway_count: int
    avg_sog: float | None


class FleetHistoryResponse(ApiModel):
    queried_ts: str
    actual_ts: str
    region: str | None
    total_vessels: int
    segments: list[FleetHistorySegmentRow]


class DestinationChangeRow(ApiModel):
    mmsi: int
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    lat: float | None
    lon: float | None
    changed_ts: str
    from_dest: str
    to_dest: str
    hours_ago: float


class DestinationChangesResponse(ApiModel):
    as_of: str
    hours: int
    total_changes: int
    rows: list[DestinationChangeRow]


class OwnerIntelRow(ApiModel):
    owner: str
    vessel_count: int
    risk_weighted: int
    avg_risk: float | None
    max_risk: int | None
    high_risk_count: int
    tanker_count: int
    bulk_count: int
    flags: list[str]
    top_segment: str | None


class OwnerIntelResponse(ApiModel):
    as_of: str
    total_owners: int
    rows: list[OwnerIntelRow]


class ChokepointAnomalyRow(ApiModel):
    chokepoint: str
    recent_count: int
    baseline_avg: float | None
    baseline_std: float | None
    z_score: float | None
    pct_change: float | None
    direction: str
    window_hours: int
    baseline_hours: int


class ChokepointAnomalyResponse(ApiModel):
    as_of: str
    window_hours: int
    baseline_hours: int
    rows: list[ChokepointAnomalyRow]


class CargoStateChangeRow(ApiModel):
    mmsi: int
    name: str | None
    imo: int | None
    kind: str | None
    segment: str | None
    zone: str
    region: str | None
    start_ts: str
    end_ts: str
    dwell_hours: float
    draught_entry: float | None
    draught_exit: float | None
    draught_change_m: float | None
    cargo_state: str
    lat: float | None
    lon: float | None
    registry_risk: int | None


class CargoStateChangesResponse(ApiModel):
    as_of: str
    days: int
    total_events: int
    rows: list[CargoStateChangeRow]


class SpeedAnomalyRow(ApiModel):
    mmsi: int
    imo: int | None
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    lat: float | None
    lon: float | None
    sog: float
    segment_median_sog: float
    z_score: float
    anomaly_type: str
    destination: str | None
    nav_status: int | None
    registry_risk: int | None


class SpeedAnomalyResponse(ApiModel):
    as_of: str
    total_vessels_checked: int
    anomaly_count: int
    rows: list[SpeedAnomalyRow]


# Phase 47: 48h Port Arrival Forecast
class ArrivalVessel(ApiModel):
    mmsi: int
    name: str | None
    segment: str | None
    kind: str | None
    laden: str | None
    eta_hours: float
    distance_nm: float
    sog: float
    destination_raw: str | None
    registry_risk: int | None


class PortArrivalForecast(ApiModel):
    port: str
    arrivals_24h: int
    arrivals_48h: int
    vessels: list[ArrivalVessel]


class PortArrivalResponse(ApiModel):
    as_of: str
    total_inbound: int
    ports: list[PortArrivalForecast]


# Phase 48: Crude Oil on Water
class CrudeSegmentRow(ApiModel):
    segment: str
    laden_count: int
    ballast_count: int
    unknown_count: int
    estimated_mb: float  # million barrels, laden vessels only


class InboundRegionRow(ApiModel):
    region: str
    vessel_count: int
    estimated_mb: float
    top_segments: list[str]


class CrudeOnWaterResponse(ApiModel):
    as_of: str
    total_laden_tankers: int
    total_ballast_tankers: int
    estimated_mb_on_water: float  # laden only
    by_segment: list[CrudeSegmentRow]
    inbound_regions: list[InboundRegionRow]  # where laden tankers are heading


# Phase 49: Chokepoint Live Status
class ChokepointStatusRow(ApiModel):
    chokepoint: str
    live_total: int
    live_transiting: int  # SOG > 4 kn
    live_waiting: int  # SOG <= 0.5 kn
    avg_transit_h_7d: float | None
    n_transits_24h: int | None  # None = not published for this strait (TRANSITS_WITHHELD)
    n_transits_7d: int | None
    pct_fwd_direction: float | None  # northbound or eastbound %


class ChokepointStatusResponse(ApiModel):
    as_of: str
    rows: list[ChokepointStatusRow]


# Phase 51: Fleet trend time-series
class FleetTrendDay(ApiModel):
    date: str  # YYYY-MM-DD
    laden: int
    ballast: int
    unknown: int
    total: int


class FleetTrendResponse(ApiModel):
    as_of: str
    days: int
    region: str | None
    series: list[FleetTrendDay]


# Phase 52: Shadow fleet monitor
class ShadowFleetRow(ApiModel):
    mmsi: int
    imo: int | None
    name: str | None
    kind: str | None
    segment: str | None
    region: str | None
    sts_count: int
    gap_count: int
    spoof_count: int
    risk_score: int | None
    ofac: bool
    flags: list[str]
    last_event_ts: str | None


class ShadowFleetResponse(ApiModel):
    as_of: str
    days: int
    total: int
    rows: list[ShadowFleetRow]


# Phase 54: Pipeline disruption map layer
class PipelineEvent(ApiModel):
    type: str | None = None
    start: str
    end: str | None = None  # None = still open in the source
    capacity_bcm_yr: float | None = None
    capacity_mbd: float | None = None
    description: str | None = None


class PipelineFlowSummary(ApiModel):
    """Measured gas flow. Negative = against the pipeline's usual direction."""

    where: str
    latest_date: str
    week_gwh_d: float  # mean of the reported days in the 7 days to latest_date
    year_ago_gwh_d: float | None = None  # same 7 days, 52 weeks earlier


class PipelineSegment(ApiModel):
    id: str
    name: str
    commodity: str
    # flowing, reduced, offline, unknown, or GEM's construction, proposed, shelved, cancelled,
    # idled, mothballed, retired
    physical_state: str
    capacity_mbd: float | None = None
    capacity_bcm_yr: float | None = None
    from_country: str
    to_country: str
    transit_countries: list[str] = []
    operator: str | None = None
    owner: str | None = None
    length_km: float | None = None
    in_service: int | None = None  # year; in the future for a planned line
    commercial_state: str | None = None
    states_served: str | None = None  # US lines (RexTag)
    capacity_bcfd: float | None = None
    data_source: str = "worldmonitor"  # which list the line is from: or "rextag", "gem"
    # Where physical_state comes from: "report" (text and link below), "gem" (its release),
    # "import" (GEM data as copied in April 2026), "none" (nobody gives a status)
    status_source: str = "none"
    status_date: str | None = None  # day of the report, or month of the release
    evidence_text: str | None = None
    evidence_url: str | None = None
    wiki_url: str | None = None  # Global Energy Monitor's page on the line, with its sources
    # "route" = mapped, "sketch" = a few points, "straight" = only its ends are known,
    # "site" = one point, "none" = no position
    geometry: str = "none"
    route: list[str] | None = None  # lines as encoded polylines, 3 decimals
    route_source: str | None = None
    site: list[float] | None = None  # [lat, lon] when geometry is "site"
    merged_ids: list[str] = []  # ids of other records of the same line, folded into this one
    also_listed_as: list[str] = []
    events: list[PipelineEvent] = []  # newest first
    flow: PipelineFlowSummary | None = None


class PipelineLostCapacity(ApiModel):
    """Capacity of lines that went offline since a date and have not come back."""

    since: str
    gas_bcm_yr: float
    oil_mbd: float
    counted: list[str]
    left_out: list[str]


class PipelinesResponse(ApiModel):
    as_of: str
    disrupted_only: bool
    routes_loaded: bool  # False = a source of routes could not be read, some lines are straight
    gem_releases: dict[str, str]  # month of the Global Energy Monitor data: "gas", "oil"
    total_offline: int
    total_reduced: int
    lost_capacity: PipelineLostCapacity
    pipelines: list[PipelineSegment]


class PipelineFlowResponse(ApiModel):
    id: str
    where: str
    dates: list[str]
    net_gwh_d: list[float]


class OwnerFleetStatusRow(ApiModel):
    owner: str
    live_count: int  # vessels currently in live feed (joined via IMO)
    laden: int
    ballast: int
    unknown: int
    top_segment: str | None
    avg_risk: float | None
    flags: list[str]
    regions: list[str]


class OwnerFleetStatusResponse(ApiModel):
    as_of: str
    kind: str | None
    total_owners: int
    rows: list[OwnerFleetStatusRow]


# Phase 54: European Supply Intelligence
class EuropeanInboundVessel(ApiModel):
    mmsi: int
    name: str | None
    segment: str | None
    kind: str | None
    laden: str | None
    eta_hours: float  # primary ETA shown: true (physics) when available, else naive
    distance_nm: float
    sog: float
    port: str
    port_region: str  # "NW Europe" | "Mediterranean" | "Baltic"
    destination_raw: str | None
    inferred_origin: str | None  # "Middle East", "Black Sea", "W Africa", etc.
    inferred_via: str | None  # chokepoint transit that gave origin, e.g. "Suez NB"
    dwt_estimate: int | None  # proxy from segment
    registry_risk: int | None
    # True ETA (Phase E): physics estimate + calibrated band + honest naive baseline
    eta_true_h: float | None = None  # physics P50 (None when no resolved prediction)
    eta_low_h: float | None = None  # calibrated P10
    eta_high_h: float | None = None  # calibrated P90
    eta_naive_h: float | None = None  # great-circle / SOG baseline
    eta_method: str | None = None  # 'ml' | 'physics' | 'naive'


class EuropeanInboundResponse(ApiModel):
    as_of: str
    horizon_h: int
    total_vessels: int
    total_laden: int
    total_dwt_laden: int  # sum of DWT estimates for laden vessels
    vessels: list[EuropeanInboundVessel]
    by_origin: dict[str, int]  # origin label -> vessel count
    by_port: dict[str, int]  # port name -> vessel count
    eta_buckets: dict[str, int]  # "0-6h", "6-12h", "12-24h", "24-48h" -> count


# Phase 55: LNG Intelligence
class LngVessel(ApiModel):
    mmsi: int
    imo: int
    name: str | None
    sog: float
    lat: float
    lon: float
    region: str | None
    destination_raw: str | None
    # null when the vessel is outbound / in transit without an EU terminal destination
    terminal: str | None
    terminal_country: str | None
    eta_hours: float | None  # primary ETA: true (physics) when available, else naive
    distance_nm: float | None
    laden: str | None  # laden / ballast / unknown
    inferred_origin: str | None  # Qatar / US Gulf / Norway / Australia / etc.
    inferred_via: str | None  # Suez NB, Gibraltar E, Cape NB, etc.
    registry_name: str | None
    owner: str | None
    # True ETA (Phase E)
    eta_true_h: float | None = None
    eta_low_h: float | None = None
    eta_high_h: float | None = None
    eta_naive_h: float | None = None
    eta_method: str | None = None


class LngLoadingVessel(ApiModel):
    mmsi: int
    imo: int
    name: str | None
    sog: float
    lat: float
    lon: float
    terminal_name: str  # nearest US loading terminal
    status: str  # "loading" (SOG < 1.5kn) or "departing" (SOG >= 1.5kn)
    destination_raw: str | None
    eu_terminal_eta_days: float | None  # ETA to nearest EU terminal after loading (~14-18d)


class LngInboundResponse(ApiModel):
    as_of: str
    total_lng_visible: int  # all LNG tankers in live AIS
    inbound_to_europe: int  # vessels with EU terminal ETA inside horizon
    bcm_inbound: float  # rough bcm estimate (assuming 3.5 bcf cargo = 0.10 bcm)
    vessels: list[LngVessel]
    by_origin: dict[str, int]
    by_terminal: dict[str, int]
    eta_buckets: dict[str, int]
    us_loading: list[LngLoadingVessel]  # US Gulf loading terminal activity


# True ETA Phase E: serving the physics ETA + calibrated interval
class EtaPrediction(ApiModel):
    """A true-ETA estimate to one resolved target (chokepoint or port)."""

    target_id: str
    target_name: str | None
    target_type: str | None  # 'chokepoint' | 'port'
    target_observed: bool | None = None  # False: outside AIS coverage, cannot be validated
    target_lat: float | None
    target_lon: float | None
    eta_p50_h: float | None  # point estimate (hours)
    eta_low_h: float | None  # calibrated P10
    eta_high_h: float | None  # calibrated P90
    eta_naive_h: float | None  # great-circle / SOG baseline (for honesty)
    method: str | None  # 'ml' | 'physics' | 'naive'
    p_arrive: float | None = None  # chance, at issue, of being seen arriving there; None: unseeable
    eta_arrival_ts: str | None  # ISO timestamp = as_of + p50
    route_dist_nm: float | None  # sea-route distance sailed
    gc_dist_nm: float | None  # great-circle distance
    route_method: str | None  # 'searoute' | 'gc'
    sog: float | None
    segment: str | None
    laden: bool | None


class EtaResponse(ApiModel):
    mmsi: int
    as_of: str
    n: int  # number of resolvable targets scored
    predictions: list[EtaPrediction]


class EtaAccuracyRow(ApiModel):
    """One backtest metric cell: a model's error in a lead bucket / target type."""

    model: str  # 'naive' | 'naive+route' | 'physics_v1'
    lead_bucket: str  # '0-6h' | '6-12h' | '12-24h' | '24-48h' | '48h+' | 'all'
    target_type: str  # 'chokepoint' | 'port' | 'all'
    lead_basis: str = "actual"  # 'actual' | 'predicted' (per-bucket); 'all' for overall rows
    n: int
    med_abs_err_h: float | None
    bias_h: float | None
    p90_abs_err_h: float | None
    interval_coverage: float | None


class EtaDriftAlert(ApiModel):
    """A persisted champion-accuracy degradation flag (True ETA Phase G)."""

    run_ts: str  # ISO timestamp of the run that tripped it
    model: str  # champion model the alert is about
    kind: str  # 'coverage' | 'med_abs_err'
    severity: str  # 'warn' | 'alert'
    metric: float  # observed value that tripped the check
    reference: float  # band edge / trailing median compared against
    detail: str  # human-readable message


class EtaAccuracyResponse(ApiModel):
    run_ts: str | None  # ISO timestamp of the latest scored run
    models: list[str]  # models present, baseline-first order
    lead_order: list[str]  # lead buckets in chronological order
    lead_basis: str = "actual"  # conditioning basis applied to per-bucket rows
    rows: list[EtaAccuracyRow]
    drift: list[EtaDriftAlert] = []  # active drift alerts from the latest run


class EtaByTargetRow(ApiModel):
    """Per-target accuracy row for one model."""

    target_id: str  # e.g. 'cp:suez', 'zone:rotterdam'
    name: str
    target_type: str  # 'chokepoint' | 'port'
    is_canal: bool
    n: int
    med_abs_err_h: float | None
    bias_h: float | None
    p90_abs_err_h: float | None
    mape: float | None
    interval_coverage: float | None
    naive_med_abs_err_h: float | None


class EtaByTargetResponse(ApiModel):
    run_ts: str | None
    rows: list[EtaByTargetRow]  # physics_v1 rows, sorted best -> worst by med_abs_err_h


class EtaTrendPoint(ApiModel):
    """One run's overall aggregate accuracy for a model."""

    run_ts: str
    naive_mae: float | None
    route_mae: float | None
    physics_mae: float | None
    n: int  # sample count for the physics row (grows over time)


class EtaTrendResponse(ApiModel):
    points: list[EtaTrendPoint]  # chronological, one per distinct run


# Destination predictor: candidate ports ranked by predicted probability
class DestinationCandidate(ApiModel):
    """One ranked candidate destination for a vessel."""

    target_id: str
    target_name: str | None
    target_type: str | None  # 'chokepoint' | 'port' | 'destination'
    target_lat: float | None
    target_lon: float | None
    prob: float | None  # predicted probability this is the true destination
    method: str | None  # 'heuristic' | 'ml'
    reported_match: bool  # True if this candidate matches the resolved AIS destination
    gc_dist_nm: float | None


class DestinationResponse(ApiModel):
    mmsi: int
    as_of: str
    n: int  # number of candidates scored
    disagrees_with_reported: bool  # True if the top candidate is NOT the reported destination
    candidates: list[DestinationCandidate]  # ranked most-likely-first


class UpcomingVessel(ApiModel):
    """One vessel's predicted arrival at a specific target."""

    mmsi: int
    name: str | None
    segment: str | None
    laden: bool | None
    target_id: str
    target_name: str
    target_type: str  # 'chokepoint' | 'port'
    remaining_h: float  # hours remaining until P50 arrival (from now)
    eta_p10_h: float | None  # hours remaining until P10 (optimistic)
    eta_p90_h: float | None  # hours remaining until P90 (pessimistic)
    route_dist_nm: float | None
    sog: float | None
    lat: float | None
    lon: float | None


class UpcomingArrivalsResponse(ApiModel):
    """Predicted inbound vessels at each target within a look-ahead window."""

    as_of: str
    horizon_h: int
    target_id: str | None  # None = all targets
    total: int
    rows: list[UpcomingVessel]


class EtaLiveRow(ApiModel):
    """One live ETA from `eta_predictions`: a vessel, a target, the served P50 and its band."""

    mmsi: int
    name: str | None
    segment: str | None
    target_id: str
    target_name: str
    target_type: str  # 'chokepoint' | 'port' | 'destination'
    target_observed: bool | None = None  # False: outside AIS coverage, cannot be validated
    method: str  # the model serving this row: 'ml' | 'physics' | 'naive'
    lead_bucket: str  # scoreboard bucket of the remaining P50 lead: '0-6h' ... '48h+'
    remaining_p50_h: float  # hours from now to the P50 arrival
    remaining_p10_h: float | None
    remaining_p90_h: float | None
    eta_arrival_ts: str | None  # ISO naive UTC
    eta_naive_h: float | None  # the great-circle / SOG baseline, hours remaining from issue
    p_arrive: float | None = None  # chance, at issue, of being seen arriving there; None: unseeable
    issued_at: str  # ISO naive UTC: when the prediction was computed


class EtaLiveResponse(ApiModel):
    """The currently served ETAs, soonest first."""

    as_of: str
    horizon_h: int
    total: int  # rows matching the filters, before `limit`
    n_out_of_reach: int = 0  # matches left out: the ship is too far to make that time
    by_method: dict[str, int]  # row count per serving model, over the same matches
    rows: list[EtaLiveRow]


class EtaLedgerCell(ApiModel):
    """Live-scored accuracy of the ledger for one slice (lead bucket, target type or model)."""

    key: str  # the slice: a lead bucket, a target type, a model name, or 'all'
    n_issued: int | None  # calls logged (None where the ledger does not count that slice)
    n_arrived: int  # calls scored against a real arrival
    n_expired: int  # calls that expired with no arrival (kept, never dropped)
    arrival_rate: float | None = None  # arrived / settled, on the slices that count both
    published: bool  # False below `min_n` arrivals: the error figures are withheld
    med_abs_err_h: float | None
    bias_h: float | None  # median signed error, predicted minus actual (negative = too early)
    naive_med_abs_err_h: float | None  # the naive baseline on the same arrived calls
    interval_coverage: float | None  # share of arrived calls whose actual lead fell in [P10, P90]


class EtaLedgerResponse(ApiModel):
    """The forecast ledger's live score: out-of-sample by construction, no backfill."""

    available: bool  # False when the ledger could not be read (database down)
    as_of: str
    started_at: str | None  # first issued_at in the ledger; None while it is empty
    n_issued: int
    n_pending: int  # issued, not yet arrived or expired
    n_arrived: int
    n_expired: int
    n_excluded: int = 0  # calls not counted: vessel not heard within the hour at issue
    signal_rule_from: str | None = None  # when that became a condition for issuing an ETA
    nominal_coverage: float  # the interval's design coverage
    min_n: int  # arrivals a slice needs before its error figures are published
    overall: EtaLedgerCell | None
    by_call_kind: list[EtaLedgerCell] = []  # reported destination, candidate port, passage
    by_lead: list[EtaLedgerCell]  # by the lead bucket the call was issued in
    by_target_type: list[EtaLedgerCell]
    by_model: list[EtaLedgerCell]


class EtaGateCase(ApiModel):
    """One (call kind, lead) case: which estimate is served there, and the test behind it."""

    call_kind: str  # 'candidate' | 'passage' | 'reported_destination'
    lead: str  # lead bucket of distance / speed at issue
    served: str  # 'model' | 'naive' | 'none' (no arrival time published)
    n: int  # arrived live calls
    n_vessels: int | None = None
    model_med_abs_err_h: float | None = None
    naive_med_abs_err_h: float | None = None
    mean_diff_h: float | None = None  # mean of |model error| - |naive error| on the same calls
    ci_lo: float | None = None
    ci_hi: float | None = None
    p_holm: float | None = None  # one-sided, corrected over every case tested; None if untested


class EtaGateResponse(ApiModel):
    """The decision in force: where the model chain is served, and where distance / speed is."""

    decided_on: str
    calls_from: str
    calls_until: str
    n_calls: int
    min_arrivals: int
    alpha: float
    vague_from_h: float  # no arrival time is published from this lead on
    cases: list[EtaGateCase]


class EtaProbBand(ApiModel):
    """Calls whose stated chance fell in one band, and the share that arrived."""

    lo: float
    hi: float
    n: int
    stated: float  # mean stated chance
    arrived: float  # share seen arriving


class EtaProbScore(ApiModel):
    """How the stated chances did on nights the fit had not seen."""

    n: int
    n_vessels: int
    arrival_rate: float
    brier: float  # mean squared error of the chance; lower is better
    brier_baseline: float  # same, for the past arrival rate of the same kind and lead
    brier_diff_ci: list[float]  # 95% interval of brier - baseline, resampling vessels
    calibration_error: float  # mean gap between stated chance and arrived share
    reliability: list[EtaProbBand]


class EtaCrewAgreement(ApiModel):
    kind: str  # 'candidate' | 'passage' | 'reported_destination'
    relation: str  # the crew's reported port against the target: 'match' | 'elsewhere' | 'none'
    n: int
    arrived: float


class EtaProbWalkForward(ApiModel):
    nights_from: str
    nights_until: str
    all: EtaProbScore
    by_kind: dict[str, EtaProbScore]
    crew_agreement: list[EtaCrewAgreement]


class EtaPortPick(ApiModel):
    """Error of the ETA to one picked port per ship-night, against knowing the port."""

    right_port: float
    right_port_ci: list[float]
    end_to_end_med_abs_err_h: float
    known_port_med_abs_err_h: float
    med_abs_err_when_right_h: float
    med_abs_err_when_wrong_h: float
    right_and_within_6h: float
    mean_err_cost_of_wrong_port_h: float
    mean_err_cost_ci: list[float]


class EtaEndToEnd(ApiModel):
    ship_nights: int
    ship_nights_with_a_port_call: int  # the ones scored: a port call seen within next_call_days
    true_port_listed: float  # share where the true port was among the ship's ETAs
    next_call_days: int
    likeliest: EtaPortPick
    nearest: EtaPortPick


class EtaArrivalProbResponse(ApiModel):
    """The chance beside each ETA: how well calibrated it was, and what a wrong port costs."""

    fitted_on: str
    calls_from: str
    calls_until: str
    n_calls: int
    walk_forward: EtaProbWalkForward
    end_to_end: EtaEndToEnd


class EtaOotSpan(ApiModel):
    first_arrival: str | None
    last_arrival: str | None
    n_samples: int
    n_voyages: int


class EtaOotTrain(EtaOotSpan):
    history_first_arrival: str | None  # first arrival in all the data, before exclusions
    model_fit: dict[str, EtaOotSpan]  # fit / calibration / gate_holdout inside the train period


class EtaOotTest(EtaOotSpan):
    n_scored: int  # rows every model could score (the common set)
    n_dropped: int  # test rows one model had no estimate for


class EtaOotOutage(ApiModel):
    start: str
    end: str
    detected_from: str
    lookback_h: float
    lookahead_h: float
    excluded_samples: int
    excluded_voyages: int
    excluded_before_outage: int
    excluded_after_outage: int
    test_after_outage: bool
    samples_before_exclusion: int


class EtaOotRow(ApiModel):
    model: str  # naive | naive+route | physics_v1 | ml_routed | served
    lead_basis: str  # 'actual' | 'predicted' | 'all' (the unconditional rows)
    lead_bucket: str
    target_type: str
    n: int
    n_voyages: int
    published: bool  # False below the publish floor: the figures are withheld
    med_abs_err_h: float | None
    bias_h: float | None
    p90_abs_err_h: float | None
    interval_coverage: float | None
    med_ci_lo: float | None  # 95% voyage-clustered bootstrap on the median (actual basis only)
    med_ci_hi: float | None


class EtaOotComparison(ApiModel):
    """Paired difference in median |err|, `model` minus `baseline` (negative = model better)."""

    lead_bucket: str
    target_type: str
    model: str
    baseline: str
    n: int
    n_voyages: int
    delta_med_abs_err_h: float | None
    ci_lo: float | None
    ci_hi: float | None


class EtaOotPublishFloor(ApiModel):
    min_samples: int
    min_voyages: int


class EtaOotBootstrap(ApiModel):
    resamples: int
    unit: str
    level: float


class EtaOotInSampleRow(ApiModel):
    model: str
    lead_bucket: str
    n: int
    med_abs_err_h: float | None
    bias_h: float | None
    interval_coverage: float | None


class EtaOotInSample(ApiModel):
    run_ts: str | None
    rows: list[EtaOotInSampleRow]


class EtaOotResponse(ApiModel):
    """The dated out-of-time validation (`analytics.eta_oot`), served from a committed JSON."""

    available: bool  # False when no result file is present
    label: str
    run_date: str | None
    run_ts: str | None
    cutoff: str | None
    pipeline: str
    train: EtaOotTrain | None
    test: EtaOotTest | None
    outage: EtaOotOutage | None
    canal_staging_h: dict[str, float]
    champion_map: dict[str, str]
    demoted: dict[str, float]
    publish_floor: EtaOotPublishFloor | None
    bootstrap: EtaOotBootstrap | None
    models: list[str]
    rows: list[EtaOotRow]
    comparisons: list[EtaOotComparison]
    in_sample: EtaOotInSample | None
    notes: list[str]


class ArrivalTarget(ApiModel):
    """Ground-truth arrival activity at one resolved target over the window."""

    target_id: str  # e.g. 'cp:suez', 'zone:rotterdam'
    name: str
    target_type: str  # 'chokepoint' | 'port'
    is_canal: bool
    arrivals: int  # closest-approach arrivals in the window
    vessels: int  # distinct MMSI that arrived
    laden_share: float | None  # share of arrivals with known laden=True (None if no laden signal)
    top_segment: str | None  # most common vessel segment among arrivals
    last_arrival_ts: str | None  # ISO timestamp of the most recent arrival


class ArrivalsResponse(ApiModel):
    """Ranking of where vessels actually arrived (mined from AIS), not where they say."""

    as_of: str
    window_days: int
    target_type: str  # filter echoed back: 'all' | 'chokepoint' | 'port'
    total_arrivals: int
    total_vessels: int  # distinct vessels arriving anywhere in the window
    rows: list[ArrivalTarget]


class MstVoyage(ApiModel):
    """One completed trip from MyShipTracking (immutable history)."""

    origin: str | None
    departure: str | None
    destination: str | None
    arrival: str | None
    distance_nm: float | None
    duration: str | None
    draught_m: float | None
    avg_speed_kn: float | None
    max_speed_kn: float | None
    stops: int | None


class MstPortCall(ApiModel):
    """One port call from MyShipTracking."""

    port: str | None
    arrival: str | None
    departure: str | None


class MstVesselData(ApiModel):
    """MyShipTracking enrichment for a vessel: particulars + latest live state + history.

    Served read-only from mst.duckdb (written by registry/crawl_mst.py). Complements
    Equasis (registry/compliance) and our own AIS analytics with movement data:
    voyage history, port calls, destination/ETA/draught.
    """

    mmsi: int
    imo: int | None = None
    name: str | None = None
    flag: str | None = None
    call_sign: str | None = None
    ship_type: str | None = None
    length_m: float | None = None
    beam_m: float | None = None
    gross_tonnage: int | None = None
    dwt: int | None = None
    year_built: int | None = None
    # latest live snapshot (volatile)
    status: str | None = None
    destination: str | None = None
    eta: str | None = None
    draught_m: float | None = None
    station: str | None = None
    position_received_utc: str | None = None
    fetched_ts: str | None = None
    # durable history
    voyages: list[MstVoyage] = []
    port_calls: list[MstPortCall] = []


# ---- Freight cycle board ----


class CycleSignal(ApiModel):
    """One monitored signal: where it stands, what would change the read, what would break it.

    `tier` carries the provenance and must be shown: 'live' is computed from ingested
    data, 'registered' is a hand-recorded observation with a source and an as-of date,
    'missing' is a published gap. `verified` is false when a registered number came
    from a secondary summary and has not been checked against the primary source.
    """

    id: str
    subsector: str
    category: str
    label: str
    tier: str
    unit: str
    value: float | None = None
    value_note: str = ""
    as_of: str | None = None
    state: str
    threshold_value: float | None = None
    threshold_label: str
    direction: str
    distance_pct: float | None = None
    expected_lag: str
    falsifier: str
    source_label: str
    source_url: str | None = None
    stale: bool = False
    review_interval_days: int | None = None
    verified: bool = False
    provenance: str = ""
    caveat: str = ""
    gap_reason: str = ""
    spark: list[float] = []


class CycleSignalsResponse(ApiModel):
    """Every registry signal, resolved. Gaps are included, not filtered out."""

    as_of: str
    registry_updated: str | None = None
    warn_band_pct: float
    signals: list[CycleSignal]


class CycleSubsector(ApiModel):
    """One of the three clocks: stage, headline rate, orderbook, coverage caveat."""

    id: str
    name: str
    stage: str
    stage_note: str
    coverage_note: str = ""
    headline: CycleSignal | None = None
    orderbook: CycleSignal | None = None


class CycleSubsectorsResponse(ApiModel):
    as_of: str
    subsectors: list[CycleSubsector]


class CycleSeriesPoint(ApiModel):
    date: str
    value: float


class CycleSeriesResponse(ApiModel):
    """One freight index history. Never spliced with another series server-side."""

    series: str
    label: str
    source_label: str
    points: list[CycleSeriesPoint]


class StraitWeek(ApiModel):
    """Ships a day through one strait, averaged over the week ending on ``date`` (a Sunday)."""

    date: str
    tanker: float
    dry_bulk: float
    container: float


class StraitHistoryResponse(ApiModel):
    """IMF PortWatch transits of one strait. Another source than our AIS: never add the two."""

    strait: str
    source_label: str
    source_url: str
    points: list[StraitWeek]


# ---- Daily brief (/brief) ----


class BriefParams(ApiModel):
    """The rules the brief was computed under, so the page can state them."""

    window_hours: int
    baseline_days: int
    min_baseline_days: int
    signal_z: float
    cadence_min: float
    vessels_min_ratio: float
    region_collapse_ratio: float


class BriefCoverage(ApiModel):
    """How well the AIS feed was heard in the window; gates every item."""

    ok: bool
    cadence: float | None  # share of the window's hourly buckets heard
    ratio: float | None  # window vessel-snapshots vs the usable baseline median
    reason: str | None  # why the window is thin, when it is
    usable_days: int  # baseline windows that were themselves well heard


class BriefItem(ApiModel):
    rank: int
    kind: str  # transits | queue | laden_share | events
    key: str
    label: str
    unit: str
    value: float | None
    baseline_median: float | None
    baseline_sigma: float | None
    n_baseline: int
    delta: float | None
    z: float | None  # robust z-score against the trailing baseline
    status: str  # signal | normal | no_baseline | coverage
    direction: str | None  # up | down, for a signal
    reason: str | None  # why an item is suppressed or unjudged
    region_coverage: float | None  # the item's region heard now / usually
    details: dict


class BriefResponse(ApiModel):
    """The latest daily brief. ``available`` is false before the first brief is computed."""

    available: bool
    as_of: str | None
    generated_at: str | None
    window_start: str | None
    window_end: str | None
    coverage: BriefCoverage | None
    n_signal: int
    n_suppressed: int
    params: BriefParams
    items: list[BriefItem]
