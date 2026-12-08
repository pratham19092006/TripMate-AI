import React, { useMemo, useState } from "react";
import { ExternalLink, Layers, MapPin, Navigation, RotateCcw, Sparkles, ZoomIn, ZoomOut } from "lucide-react";
import type { PlaceCoordinates } from "../../types/trip";
import { Badge } from "./Badge";

export interface MapStopPoint {
  id: string;
  title: string;
  subtitle?: string | null;
  dayNumber?: number;
  category: string;
  group?: "itinerary" | "stay" | "attraction";
  verified?: boolean;
  coordinates: PlaceCoordinates;
  timeWindow?: string | null;
}

export interface UnmappedSuggestionItem {
  id: string;
  dayNumber: number;
  title: string;
  timeWindow?: string | null;
}

interface CoordinateMapProps {
  destination: string;
  points: MapStopPoint[];
  unmappedSuggestions?: UnmappedSuggestionItem[];
}

export const CoordinateMap: React.FC<CoordinateMapProps> = ({
  destination,
  points,
  unmappedSuggestions = [],
}) => {
  const [selectedId, setSelectedId] = useState<string | null>(points[0]?.id ?? null);
  const [filterGroup, setFilterGroup] = useState<"all" | "itinerary" | "stay" | "attraction">("all");
  const [mapMode, setMapMode] = useState<"vector" | "osm">("vector");
  const [zoom, setZoom] = useState<number>(1);

  const filteredPoints = useMemo(() => {
    if (filterGroup === "all") return points;
    return points.filter((p) => (p.group ?? "itinerary") === filterGroup);
  }, [points, filterGroup]);

  const projected = useMemo(() => {
    if (filteredPoints.length === 0) return [];
    const lats = filteredPoints.map((p) => p.coordinates.latitude);
    const lons = filteredPoints.map((p) => p.coordinates.longitude);
    const minLat = Math.min(...lats);
    const maxLat = Math.max(...lats);
    const minLon = Math.min(...lons);
    const maxLon = Math.max(...lons);
    const latSpan = Math.max(maxLat - minLat, 0.02);
    const lonSpan = Math.max(maxLon - minLon, 0.02);

    return filteredPoints.map((pt, index) => {
      const rawX = 64 + ((pt.coordinates.longitude - minLon) / lonSpan) * 512;
      const rawY = 264 - ((pt.coordinates.latitude - minLat) / latSpan) * 204;
      const x = 320 + (rawX - 320) * zoom;
      const y = 160 + (rawY - 160) * zoom;
      return {
        ...pt,
        index: index + 1,
        x,
        y,
      };
    });
  }, [filteredPoints, zoom]);

  const activePoint =
    projected.find((p) => p.id === selectedId) ?? projected[0] ?? null;

  const osmSearchUrl = activePoint
    ? `https://www.openstreetmap.org/?mlat=${activePoint.coordinates.latitude}&mlon=${activePoint.coordinates.longitude}#map=14/${activePoint.coordinates.latitude}/${activePoint.coordinates.longitude}`
    : `https://www.openstreetmap.org/search?query=${encodeURIComponent(destination)}`;

  const osmEmbedUrl = activePoint
    ? (() => {
        const lat = activePoint.coordinates.latitude;
        const lon = activePoint.coordinates.longitude;
        const pad = 0.025 / zoom;
        return `https://www.openstreetmap.org/export/embed.html?bbox=${(lon - pad).toFixed(4)}%2C${(
          lat - pad
        ).toFixed(4)}%2C${(lon + pad).toFixed(4)}%2C${(lat + pad).toFixed(
          4
        )}&layer=mapnik&marker=${lat.toFixed(5)}%2C${lon.toFixed(5)}`;
      })()
    : null;

  const itineraryOnlyPoints = projected.filter((p) => (p.group ?? "itinerary") === "itinerary");
  const polylinePoints = itineraryOnlyPoints
    .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(" ");

  if (points.length === 0) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <div className="tm-empty-visual">
          <MapPin size={28} color="#5B46F6" />
          <div>
            <strong>Verified GPS Coordinates Unavailable</strong>
            <p className="tm-note-text" style={{ marginTop: 4 }}>
              No verified Geoapify coordinates were returned for {destination}, so no map pins or
              distances were fabricated.
            </p>
          </div>
          <a
            className="tm-ext-link"
            href={osmSearchUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            Open {destination} on OpenStreetMap <ExternalLink size={13} />
          </a>
        </div>

        {unmappedSuggestions.length > 0 && (
          <div className="tm-dashboard-subcard">
            <div className="tm-item-card__top" style={{ marginBottom: 8 }}>
              <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: "0.9rem" }}>
                <Sparkles size={15} color="#5B46F6" /> General AI Stops (Unverified Locations)
              </strong>
              <Badge variant="warning">Not plotted on map</Badge>
            </div>
            <div className="tm-slot-list">
              {unmappedSuggestions.map((s) => (
                <div key={s.id} className="tm-slot-row">
                  <span style={{ fontSize: "0.85rem", fontWeight: 600 }}>
                    Day {s.dayNumber}: {s.title}
                  </span>
                  {s.timeWindow && <span className="tm-item-card__meta tabular-nums">{s.timeWindow}</span>}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Interactive Filter & Map Layer Controls */}
      <div className="tm-nl-actions" style={{ justifyContent: "space-between" }}>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }} role="group" aria-label="Filter map pins">
          {(
            [
              { id: "all", label: `All Verified (${points.length})` },
              {
                id: "itinerary",
                label: `Itinerary (${points.filter((p) => (p.group ?? "itinerary") === "itinerary").length})`,
              },
              {
                id: "stay",
                label: `Stays (${points.filter((p) => p.group === "stay").length})`,
              },
              {
                id: "attraction",
                label: `Attractions (${points.filter((p) => p.group === "attraction").length})`,
              },
            ] as const
          ).map((f) => (
            <button
              key={f.id}
              type="button"
              className={`tm-chip ${filterGroup === f.id ? "is-selected" : ""}`}
              style={{ padding: "5px 12px", fontSize: "0.8rem" }}
              onClick={() => setFilterGroup(f.id)}
            >
              {f.label}
            </button>
          ))}
        </div>

        <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
          <button
            type="button"
            className={`tm-chip ${mapMode === "vector" ? "is-selected" : ""}`}
            style={{ padding: "5px 10px", fontSize: "0.78rem" }}
            onClick={() => setMapMode("vector")}
          >
            <Layers size={13} /> Spatial View
          </button>
          {osmEmbedUrl && (
            <button
              type="button"
              className={`tm-chip ${mapMode === "osm" ? "is-selected" : ""}`}
              style={{ padding: "5px 10px", fontSize: "0.78rem" }}
              onClick={() => setMapMode("osm")}
            >
              <Navigation size={13} /> OpenStreetMap Embed
            </button>
          )}
          <button
            type="button"
            aria-label="Zoom out map"
            className="tm-chip"
            style={{ padding: "5px 8px" }}
            onClick={() => setZoom((z) => Math.max(0.7, Number((z - 0.25).toFixed(2))))}
          >
            <ZoomOut size={13} />
          </button>
          <button
            type="button"
            aria-label="Zoom in map"
            className="tm-chip"
            style={{ padding: "5px 8px" }}
            onClick={() => setZoom((z) => Math.min(2.2, Number((z + 0.25).toFixed(2))))}
          >
            <ZoomIn size={13} />
          </button>
          {zoom !== 1 && (
            <button
              type="button"
              aria-label="Reset map zoom"
              className="tm-chip"
              style={{ padding: "5px 8px" }}
              onClick={() => setZoom(1)}
            >
              <RotateCcw size={13} />
            </button>
          )}
        </div>
      </div>

      <div className="tm-map-layout" data-testid="trip-coordinate-map">
        <div className="tm-map-canvas-wrap">
          {mapMode === "osm" && osmEmbedUrl ? (
            <iframe
              title={`OpenStreetMap of ${destination}`}
              src={osmEmbedUrl}
              style={{ width: "100%", height: 320, border: 0, display: "block" }}
              loading="lazy"
            />
          ) : (
            <svg
              viewBox="0 0 640 320"
              className="tm-map-svg"
              role="img"
              aria-label={`Coordinate map of ${destination} stops`}
            >
              <defs>
                <linearGradient id="tmMapBg" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0%" stopColor="#EEF2FF" />
                  <stop offset="100%" stopColor="#F8FAFC" />
                </linearGradient>
              </defs>
              <rect x="0" y="0" width="640" height="320" rx="14" fill="url(#tmMapBg)" />
              {[80, 160, 240].map((gy) => (
                <line key={`h-${gy}`} x1="24" y1={gy} x2="616" y2={gy} stroke="#E2E8F0" strokeDasharray="4 4" />
              ))}
              {[160, 320, 480].map((gx) => (
                <line key={`v-${gx}`} x1={gx} y1="24" x2={gx} y2="296" stroke="#E2E8F0" strokeDasharray="4 4" />
              ))}

              {itineraryOnlyPoints.length > 1 && (
                <polyline
                  fill="none"
                  stroke="#5B46F6"
                  strokeOpacity="0.45"
                  strokeWidth="2.5"
                  strokeDasharray="6 5"
                  points={polylinePoints}
                />
              )}

              {projected.map((pt) => {
                const isSelected = activePoint?.id === pt.id;
                const pinColor =
                  pt.group === "stay" ? "#059669" : pt.group === "attraction" ? "#0284C7" : "#5B46F6";
                return (
                  <g
                    key={pt.id}
                    transform={`translate(${pt.x}, ${pt.y})`}
                    onClick={() => setSelectedId(pt.id)}
                    style={{ cursor: "pointer" }}
                  >
                    {isSelected && <circle r="19" fill={pinColor} fillOpacity="0.18" />}
                    <circle
                      r={isSelected ? 13 : 11}
                      fill={isSelected ? pinColor : "#FFFFFF"}
                      stroke={pinColor}
                      strokeWidth="2.5"
                    />
                    <text
                      textAnchor="middle"
                      dy="4"
                      fontSize="11"
                      fontWeight="700"
                      fill={isSelected ? "#FFFFFF" : pinColor}
                    >
                      {pt.index}
                    </text>
                  </g>
                );
              })}
            </svg>
          )}

          {activePoint && (
            <div className="tm-map-active-bar">
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <strong>
                    #{activePoint.index} {activePoint.title}
                  </strong>
                  <Badge variant={activePoint.verified === false ? "warning" : "success"}>
                    {activePoint.verified === false ? "Suggested" : "Verified Coordinates"}
                  </Badge>
                </div>
                <div className="tm-item-card__meta tabular-nums">
                  {activePoint.dayNumber ? `Day ${activePoint.dayNumber} • ` : `${activePoint.category} • `}
                  {activePoint.timeWindow ? `${activePoint.timeWindow} • ` : ""}
                  Lat {activePoint.coordinates.latitude.toFixed(4)}, Lon{" "}
                  {activePoint.coordinates.longitude.toFixed(4)}
                </div>
              </div>
              <a
                className="tm-ext-link"
                href={osmSearchUrl}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open in OpenStreetMap <ExternalLink size={12} />
              </a>
            </div>
          )}
        </div>

        <div className="tm-map-stop-list">
          {projected.map((pt) => {
            const isSelected = activePoint?.id === pt.id;
            return (
              <button
                key={pt.id}
                type="button"
                onClick={() => setSelectedId(pt.id)}
                className={`tm-map-stop-btn ${isSelected ? "is-selected" : ""}`}
              >
                <span className="tm-map-stop-num tabular-nums">{pt.index}</span>
                <span style={{ flex: 1, textAlign: "left" }}>
                  <strong style={{ display: "block", fontSize: "0.86rem", color: "#111827" }}>
                    {pt.title}
                  </strong>
                  <span style={{ display: "block", fontSize: "0.76rem", color: "#64748B" }}>
                    {pt.subtitle ||
                      `${pt.coordinates.latitude.toFixed(3)}, ${pt.coordinates.longitude.toFixed(3)}`}
                  </span>
                </span>
                <Badge variant={pt.dayNumber ? (isSelected ? "violet" : "muted") : "muted"}>
                  {pt.dayNumber ? `Day ${pt.dayNumber}` : pt.category}
                </Badge>
              </button>
            );
          })}
          <div className="tm-map-hint">
            <Navigation size={13} /> Only Geoapify-verified place coordinates are plotted; no routes or
            distances are invented.
          </div>
        </div>
      </div>

      {unmappedSuggestions.length > 0 && (
        <div className="tm-dashboard-subcard">
          <div className="tm-item-card__top" style={{ marginBottom: 8 }}>
            <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: "0.88rem" }}>
              <Sparkles size={14} color="#5B46F6" /> General AI Suggestions (No GPS Coordinates)
            </strong>
            <Badge variant="warning">{unmappedSuggestions.length} item(s)</Badge>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {unmappedSuggestions.slice(0, 6).map((s) => (
              <Badge key={s.id} variant="muted">
                Day {s.dayNumber}: {s.title}
              </Badge>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
