import React from "react";

interface CardProps {
  children: React.ReactNode;
  className?: string;
}

export const Card: React.FC<CardProps> = ({ children, className = "" }) => (
  <div className={`tm-card ${className}`.trim()}>{children}</div>
);

interface StatTileProps {
  label: string;
  value: React.ReactNode;
}

export const StatTile: React.FC<StatTileProps> = ({ label, value }) => (
  <div className="tm-stat-tile">
    <div className="tm-stat-tile__label">{label}</div>
    <div className="tm-stat-tile__value tabular-nums">{value}</div>
  </div>
);

