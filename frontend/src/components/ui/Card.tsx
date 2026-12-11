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
  icon?: React.ReactNode;
  rightIcon?: React.ReactNode;
  progressPercent?: number;
  subtitle?: React.ReactNode;
}

export const StatTile: React.FC<StatTileProps> = ({
  label,
  value,
  icon,
  rightIcon,
  progressPercent,
  subtitle,
}) => (
  <div className="tm-stat-tile">
    <div className="tm-stat-tile__head">
      <div className="tm-stat-tile__label">
        {icon}
        <span>{label}</span>
      </div>
      {rightIcon && <span className="tm-stat-tile__right-icon">{rightIcon}</span>}
    </div>
    <div className="tm-stat-tile__value tabular-nums">{value}</div>
    {typeof progressPercent === "number" && (
      <div className="tm-stat-tile__track" aria-hidden="true">
        <div
          className="tm-stat-tile__fill"
          style={{ width: `${Math.max(0, Math.min(100, progressPercent))}%` }}
        />
      </div>
    )}
    {subtitle && <div className="tm-stat-tile__sub">{subtitle}</div>}
  </div>
);

