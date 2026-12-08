import React from "react";

interface BrandLogoProps {
  variant?: "light" | "dark";
  onClick?: () => void;
}

export const BrandLogo: React.FC<BrandLogoProps> = ({ variant = "dark", onClick }) => {
  const fillColor = variant === "light" ? "#FFFFFF" : "#5B46F6";
  const textColor = variant === "light" ? "#FFFFFF" : "#111827";

  return (
    <button type="button" className="tm-brand" onClick={onClick} aria-label="TripMate AI Home">
      <svg
        width="28"
        height="28"
        viewBox="0 0 28 28"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <path
          d="M24.6 3.4L3.8 11.9C2.9 12.3 2.9 13.6 3.9 13.9L12.1 16.5L14.7 24.7C15 25.7 16.3 25.7 16.7 24.8L25.2 4C25.5 3.3 25.3 3.1 24.6 3.4Z"
          fill={fillColor}
        />
        <path
          d="M12.1 16.5L24.8 3.6"
          stroke={variant === "light" ? "#5B46F6" : "#FFFFFF"}
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      </svg>
      <span className="tm-brand__text" style={{ color: textColor }}>
        TripMate AI
      </span>
    </button>
  );
};

