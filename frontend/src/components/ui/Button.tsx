import React from "react";

export type ButtonVariant = "primary" | "secondary" | "outline" | "hero-soft";

interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: "sm" | "md";
  pill?: boolean;
  fullWidth?: boolean;
}

export const Button: React.FC<ButtonProps> = ({
  variant = "primary",
  size = "md",
  pill = false,
  fullWidth = false,
  className = "",
  children,
  ...props
}) => {
  const classes = [
    "tm-btn",
    `tm-btn--${variant}`,
    size === "sm" ? "tm-btn--sm" : "",
    pill ? "tm-btn--pill" : "",
    fullWidth ? "tm-btn--full" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <button className={classes} {...props}>
      {children}
    </button>
  );
};

