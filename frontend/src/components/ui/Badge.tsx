import React from "react";

export type BadgeVariant = "violet" | "success" | "muted" | "warning" | "error";

interface BadgeProps {
  variant?: BadgeVariant;
  children: React.ReactNode;
}

export const Badge: React.FC<BadgeProps> = ({ variant = "violet", children }) => (
  <span className={`tm-badge tm-badge--${variant}`}>{children}</span>
);

