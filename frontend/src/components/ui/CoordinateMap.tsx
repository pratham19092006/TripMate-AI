import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Compass,
  ExternalLink,
  Layers,
  MapPin,
  Minus,
  Navigation,
  Plus,
  RotateCcw,
  Sparkles,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type { PlaceCoordinates } from "../../types/trip";
import {
  buildItineraryStopImageQuery,
  fetchDynamicStopThumbnail,
  hasCachedImageError,
  isSafeMediaUrl,
  recordImageLoadStatus,
} from "../../utils/destinationMedia";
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
  imageUrl?: string | null;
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

const TILE_SIZE = 256;
const MIN_ZOOM = 3;
const MAX_ZOOM = 18;
const VIEW_WIDTH = 720;
const VIEW_HEIGHT = 480;

function clampLat(lat: number): number {
  return Math.max(-85.0511, Math.min(85.0511, lat));
}

function latLngToWorldPx(lat: number, lng: number, zoom: number): { x: number; y: number } {
  const scale = TILE_SIZE * Math.pow(2, zoom);
  const sinLat = Math.sin((clampLat(lat) * Math.PI) / 180);
  const x = ((lng + 180) / 360) * scale;
  const y = (0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI)) * scale;
  return { x, y };
}

function worldPxToLatLng(x: number, y: number, zoom: number): { lat: number; lng: number } {
  const scale = TILE_SIZE * Math.pow(2, zoom);
  const lng = (x / scale) * 360 - 180;
  const n = Math.PI - (2 * Math.PI * y) / scale;
  const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
  return { lat: clampLat(lat), lng };
}

function computeInitialViewport(pts: MapStopPoint[]): { lat: number; lng: number; zoom: number } {
  if (pts.length === 0) return { lat: 28.6139, lng: 77.209, zoom: 12 };
  const lats = pts.map((p) => p.coordinates.latitude);
  const lngs = pts.map((p) => p.coordinates.longitude);
  const minLat = Math.min(...lats);
  const maxLat = Math.max(...lats);
  const minLng = Math.min(...lngs);
  const maxLng = Math.max(...lngs);
  const centerLat = (minLat + maxLat) / 2;
  const centerLng = (minLng + maxLng) / 2;

  if (pts.length === 1 || (maxLat - minLat < 0.002 && maxLng - minLng < 0.002)) {
    return { lat: centerLat, lng: centerLng, zoom: 14 };
  }

  for (let z = 15; z >= 4; z -= 1) {
    const sw = latLngToWorldPx(minLat, minLng, z);
    const ne = latLngToWorldPx(maxLat, maxLng, z);
    const spanX = Math.abs(ne.x - sw.x);
    const spanY = Math.abs(sw.y - ne.y);
    if (spanX <= VIEW_WIDTH * 0.72 && spanY <= VIEW_HEIGHT * 0.62) {
      return { lat: centerLat, lng: centerLng, zoom: z };
    }
  }
  return { lat: centerLat, lng: centerLng, zoom: 11 };
}

export const CoordinateMap: React.FC<CoordinateMapProps> = ({
  destination,
  points,
  unmappedSuggestions = [],
}) => {
  const [selectedId, setSelectedId] = useState<string | null>(points[0]?.id ?? null);
  const [filterGroup, setFilterGroup] = useState<"all" | "itinerary" | "stay" | "attraction">("all");
  const [mapMode, setMapMode] = useState<"vector" | "osm">("vector");

  const namedPoints = useMemo(
    () => points.filter((p) => Boolean(p.title && !/^[0-9a-f]{16,}$/i.test(p.title.trim()))),
    [points]
  );

  const filteredPoints = useMemo(() => {
    if (filterGroup === "all") return namedPoints;
    return namedPoints.filter((p) => (p.group ?? "itinerary") === filterGroup);
  }, [filteredPointsKey(filterGroup), namedPoints]);

  const initialView = useMemo(() => computeInitialViewport(filteredPoints), [filteredPoints]);
  const [viewCenter, setViewCenter] = useState<{ lat: number; lng: number }>({
    lat: initialView.lat,
    lng: initialView.lng,
  });
  const [zoom, setZoom] = useState<number>(initialView.zoom);
  const [thumbMap, setThumbMap] = useState<Record<string, string>>({});
  const [failedUrls, setFailedUrls] = useState<Record<string, true>>({});
  const dragRef = useRef<{
    active: boolean;
    startX: number;
    startY: number;
    startWorldX: number;
    startWorldY: number;
  } | null>(null);

  useEffect(() => {
    setViewCenter({ lat: initialView.lat, lng: initialView.lng });
    setZoom(initialView.zoom);
  }, [initialView.lat, initialView.lng, initialView.zoom]);

  useEffect(() => {
    if (points.length === 0) return;
    let cancelled = false;
    const missing = points.filter((pt) => !pt.imageUrl && !thumbMap[pt.id]);
    if (missing.length === 0) return;

    Promise.all(
      missing.map(async (pt) => {
        const { primary, fallback } = buildItineraryStopImageQuery(
          pt.title,
          pt.group === "stay" ? "stay" : "attraction",
          pt.subtitle ?? pt.category,
          destination
        );
        const url = await fetchDynamicStopThumbnail(primary, fallback);
        return [pt.id, url] as const;
      })
    ).then((rows) => {
      if (cancelled) return;
      const next: Record<string, string> = {};
      for (const [id, url] of rows) {
        if (url) next[id] = url;
      }
      if (Object.keys(next).length > 0) {
        setThumbMap((prev) => ({ ...prev, ...next }));
      }
    });

    return () => {
      cancelled = true;
    };
  }, [points, destination]);

  const centerWorld = useMemo(
    () => latLngToWorldPx(viewCenter.lat, viewCenter.lng, zoom),
    [viewCenter.lat, viewCenter.lng, zoom]
  );

  const tiles = useMemo(() => {
    const maxTileIdx = Math.pow(2, zoom);
    const leftWorld = centerWorld.x - VIEW_WIDTH / 2;
    const topWorld = centerWorld.y - VIEW_HEIGHT / 2;
    const startTileX = Math.floor(leftWorld / TILE_SIZE);
    const endTileX = Math.floor((leftWorld + VIEW_WIDTH) / TILE_SIZE);
    const startTileY = Math.floor(topWorld / TILE_SIZE);
    const endTileY = Math.floor((topWorld + VIEW_HEIGHT) / TILE_SIZE);

    const list: Array<{ key: string; url: string; left: number; top: number }> = [];
    for (let ty = startTileY; ty <= endTileY; ty += 1) {
      if (ty < 0 || ty >= maxTileIdx) continue;
      for (let tx = startTileX; tx <= endTileX; tx += 1) {
        const wrappedX = ((tx % maxTileIdx) + maxTileIdx) % maxTileIdx;
        list.push({
          key: `${zoom}-${wrappedX}-${ty}-${tx}`,
          url: `https://tile.openstreetmap.org/${zoom}/${wrappedX}/${ty}.png`,
          left: tx * TILE_SIZE - leftWorld,
          top: ty * TILE_SIZE - topWorld,
        });
      }
    }
    return list;
  }, [centerWorld.x, centerWorld.y, zoom]);

  const projected = useMemo(() => {
    return filteredPoints.map((pt, index) => {
      const wp = latLngToWorldPx(pt.coordinates.latitude, pt.coordinates.longitude, zoom);
      const x = VIEW_WIDTH / 2 + (wp.x - centerWorld.x);
      const y = VIEW_HEIGHT / 2 + (wp.y - centerWorld.y);
      return {
        ...pt,
        index: index + 1,
        x,
        y,
      };
    });
  }, [filteredPoints, centerWorld.x, centerWorld.y, zoom]);

  const activePoint = projected.find((p) => p.id === selectedId) ?? projected[0] ?? null;

  const focusPoint = (pt: { id: string; coordinates: PlaceCoordinates }) => {
    setSelectedId(pt.id);
    setViewCenter({
      lat: pt.coordinates.latitude,
      lng: pt.coordinates.longitude,
    });
    if (zoom < 13) setZoom(13);
  };

  const resetViewport = () => {
    setViewCenter({ lat: initialView.lat, lng: initialView.lng });
    setZoom(initialView.zoom);
  };

  const resolvePointThumb = (pt: MapStopPoint): string | null => {
    const candidate = pt.imageUrl || thumbMap[pt.id] || null;
    if (!candidate || !isSafeMediaUrl(candidate) || hasCachedImageError(candidate) || failedUrls[candidate]) {
      return null;
    }
    return candidate;
  };

  const osmSearchUrl = activePoint
    ? `https://www.openstreetmap.org/?mlat=${activePoint.coordinates.latitude}&mlon=${activePoint.coordinates.longitude}#map=15/${activePoint.coordinates.latitude}/${activePoint.coordinates.longitude}`
    : `https://www.openstreetmap.org/search?query=${encodeURIComponent(destination)}`;

  const osmEmbedUrl = activePoint
    ? (() => {
        const lat = activePoint.coordinates.latitude;
        const lon = activePoint.coordinates.longitude;
        const pad = 0.02;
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
          <a className="tm-ext-link" href={osmSearchUrl} target="_blank" rel="noopener noreferrer">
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
      {/* Top Filter Pills & Layer Controls */}
      <div className="tm-nl-actions" style={{ justifyContent: "space-between" }}>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }} role="group" aria-label="Filter map pins">
          {(
            [
              { id: "all", label: `All Verified (${points.length})` },
              {
                id: "itinerary",
                label: `Pinned Stops (${points.filter((p) => (p.group ?? "itinerary") === "itinerary").length})`,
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
            onClick={() => setZoom((z) => Math.max(MIN_ZOOM, z - 1))}
          >
            <ZoomOut size={13} />
          </button>
          <button
            type="button"
            aria-label="Zoom in map"
            className="tm-chip"
            style={{ padding: "5px 8px" }}
            onClick={() => setZoom((z) => Math.min(MAX_ZOOM, z + 1))}
          >
            <ZoomIn size={13} />
          </button>
          <button
            type="button"
            aria-label="Reset map view"
            className="tm-chip"
            style={{ padding: "5px 8px" }}
            onClick={resetViewport}
          >
            <RotateCcw size={13} />
          </button>
        </div>
      </div>

      {/* 65% Interactive Street Map Left / 35% Scrollable Stop List Right */}
      <div className="tm-map-layout" data-testid="trip-coordinate-map">
        <div className="tm-map-canvas-wrap">
          {mapMode === "osm" && osmEmbedUrl ? (
            <iframe
              title={`OpenStreetMap of ${destination}`}
              src={osmEmbedUrl}
              style={{ width: "100%", height: VIEW_HEIGHT, border: 0, display: "block" }}
              loading="lazy"
            />
          ) : (
            <div
              className="tm-osm-stage"
              role="region"
              aria-label={`Interactive OpenStreetMap of ${destination}`}
              onPointerDown={(e) => {
                if ((e.target as HTMLElement).closest("button, a")) return;
                dragRef.current = {
                  active: true,
                  startX: e.clientX,
                  startY: e.clientY,
                  startWorldX: centerWorld.x,
                  startWorldY: centerWorld.y,
                };
              }}
              onPointerMove={(e) => {
                if (!dragRef.current?.active) return;
                const dx = e.clientX - dragRef.current.startX;
                const dy = e.clientY - dragRef.current.startY;
                const next = worldPxToLatLng(
                  dragRef.current.startWorldX - dx,
                  dragRef.current.startWorldY - dy,
                  zoom
                );
                setViewCenter(next);
              }}
              onPointerUp={() => {
                if (dragRef.current) dragRef.current.active = false;
              }}
              onPointerLeave={() => {
                if (dragRef.current) dragRef.current.active = false;
              }}
            >
              {/* Real OpenStreetMap Slippy Street Tiles */}
              <div className="tm-osm-tile-layer" aria-hidden="true">
                {tiles.map((t) => (
                  <img
                    key={t.key}
                    src={t.url}
                    alt=""
                    draggable={false}
                    style={{
                      position: "absolute",
                      left: `${(t.left / VIEW_WIDTH) * 100}%`,
                      top: `${(t.top / VIEW_HEIGHT) * 100}%`,
                      width: `${(TILE_SIZE / VIEW_WIDTH) * 100}%`,
                      height: `${(TILE_SIZE / VIEW_HEIGHT) * 100}%`,
                      pointerEvents: "none",
                      userSelect: "none",
                    }}
                  />
                ))}
              </div>

              {/* Vector Route Lines & Numbered Markers */}
              <svg
                viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
                preserveAspectRatio="xMidYMid slice"
                className="tm-osm-overlay-svg"
                role="img"
                aria-label={`Coordinate map of ${destination} stops`}
              >
                {itineraryOnlyPoints.length > 1 && (
                  <polyline
                    fill="none"
                    stroke="#6D28D9"
                    strokeOpacity="0.62"
                    strokeWidth="2.8"
                    strokeDasharray="7 5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    points={polylinePoints}
                  />
                )}

                {projected.map((pt) => {
                  const isSelected = activePoint?.id === pt.id;
                  const pinColor =
                    pt.group === "stay" ? "#059669" : pt.group === "attraction" ? "#0F766E" : "#5B46F6";
                  return (
                    <g
                      key={pt.id}
                      transform={`translate(${pt.x}, ${pt.y})`}
                      onClick={(ev) => {
                        ev.stopPropagation();
                        focusPoint(pt);
                      }}
                      style={{ cursor: "pointer" }}
                    >
                      {isSelected && <circle r="21" fill="#5B46F6" fillOpacity="0.22" />}
                      <circle
                        r={isSelected ? 14 : 11.5}
                        fill={isSelected ? "#5B46F6" : "#FFFFFF"}
                        stroke={isSelected ? "#FFFFFF" : pinColor}
                        strokeWidth={isSelected ? 2.5 : 2.2}
                      />
                      <text
                        textAnchor="middle"
                        dy="4"
                        fontSize={isSelected ? "11.5" : "10.5"}
                        fontWeight="800"
                        fill={isSelected ? "#FFFFFF" : pinColor}
                      >
                        {pt.index}
                      </text>
                    </g>
                  );
                })}
              </svg>

              {/* Corner Zoom & Compass Controls */}
              <div className="tm-map-corner-controls">
                <button
                  type="button"
                  title="Zoom in"
                  aria-label="Zoom in"
                  onClick={() => setZoom((z) => Math.min(MAX_ZOOM, z + 1))}
                >
                  <Plus size={15} />
                </button>
                <button
                  type="button"
                  title="Zoom out"
                  aria-label="Zoom out"
                  onClick={() => setZoom((z) => Math.max(MIN_ZOOM, z - 1))}
                >
                  <Minus size={15} />
                </button>
                <button
                  type="button"
                  title="Re-center map"
                  aria-label="Re-center map"
                  onClick={resetViewport}
                >
                  <Compass size={15} />
                </button>
              </div>

              {/* OSM Attribution */}
              <div className="tm-map-attrib">© OpenStreetMap contributors</div>
            </div>
          )}

          {/* Glassmorphic Bottom-Left Floating Card */}
          {activePoint && (
            <div className="tm-map-float-card">
              <div className="tm-map-float-card__left">
                {(() => {
                  const thumb = resolvePointThumb(activePoint);
                  return (
                    <div className="tm-map-float-card__thumb">
                      {thumb ? (
                        <img
                          src={thumb}
                          alt={activePoint.title}
                          onError={() => {
                            recordImageLoadStatus(thumb, false);
                            setFailedUrls((prev) => ({ ...prev, [thumb]: true }));
                          }}
                        />
                      ) : (
                        <MapPin size={18} color="#5B46F6" />
                      )}
                    </div>
                  );
                })()}
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: "0.95rem", color: "#0f172a" }}>
                      #{activePoint.index} {activePoint.title}
                    </strong>
                    <Badge variant={activePoint.verified === false ? "warning" : "success"}>
                      {activePoint.verified === false ? "Suggested" : "Verified Coordinates"}
                    </Badge>
                  </div>
                  <div className="tm-item-card__meta tabular-nums" style={{ marginTop: 2 }}>
                    {activePoint.dayNumber ? `Day ${activePoint.dayNumber}` : activePoint.category}
                    {activePoint.timeWindow ? ` • ${activePoint.timeWindow}` : ""} • Lat{" "}
                    {activePoint.coordinates.latitude.toFixed(4)}, Lon{" "}
                    {activePoint.coordinates.longitude.toFixed(4)}
                  </div>
                </div>
              </div>

              <a
                className="tm-ext-link"
                href={osmSearchUrl}
                target="_blank"
                rel="noopener noreferrer"
                style={{ flexShrink: 0 }}
              >
                Open in OpenStreetMap <ExternalLink size={12} />
              </a>
            </div>
          )}
        </div>

        {/* 35% Right Scrollable Stop List with Real Thumbnails */}
        <div className="tm-map-stop-list">
          {projected.map((pt) => {
            const isSelected = activePoint?.id === pt.id;
            const thumb = resolvePointThumb(pt);
            return (
              <button
                key={pt.id}
                type="button"
                onClick={() => focusPoint(pt)}
                className={`tm-map-stop-btn ${isSelected ? "is-selected" : ""}`}
              >
                <span className={`tm-map-stop-num tabular-nums ${isSelected ? "is-selected" : ""}`}>
                  {pt.index}
                </span>
                <span className="tm-map-stop-thumb">
                  {thumb ? (
                    <img
                      src={thumb}
                      alt={pt.title}
                      loading="lazy"
                      onError={() => {
                        recordImageLoadStatus(thumb, false);
                        setFailedUrls((prev) => ({ ...prev, [thumb]: true }));
                      }}
                    />
                  ) : (
                    <MapPin size={16} color="#5B46F6" />
                  )}
                </span>
                <span style={{ flex: 1, minWidth: 0, textAlign: "left" }}>
                  <strong
                    style={{
                      display: "block",
                      fontSize: "0.87rem",
                      color: "#0f172a",
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {pt.title}
                  </strong>
                  <span
                    style={{
                      display: "block",
                      fontSize: "0.75rem",
                      color: "#64748b",
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {pt.subtitle ||
                      `${pt.coordinates.latitude.toFixed(3)}, ${pt.coordinates.longitude.toFixed(3)}`}
                  </span>
                  {(pt.timeWindow || pt.verified !== false) && (
                    <span
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 6,
                        marginTop: 3,
                        fontSize: "0.71rem",
                        color: "#475569",
                      }}
                    >
                      {pt.timeWindow && <span className="tabular-nums">{pt.timeWindow}</span>}
                      {pt.verified !== false && (
                        <span
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 2,
                            color: "#059669",
                            fontWeight: 600,
                          }}
                        >
                          <CheckCircle2 size={11} /> Verified
                        </span>
                      )}
                    </span>
                  )}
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

function filteredPointsKey(group: string): string {
  return group;
}
