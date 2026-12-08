import React, { useState } from "react";
import { Menu, X } from "lucide-react";
import { BrandLogo } from "./BrandLogo";
import { Button } from "./ui/Button";

export type NavTab = "home" | "dashboard" | "plan" | "profile" | "explore" | "saved";

interface NavbarProps {
  variant?: "hero" | "solid";
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  onGetStarted?: () => void;
  profileLabel?: string | null;
}

const NAV_ITEMS: Array<{ id: NavTab; label: string }> = [
  { id: "home", label: "Home" },
  { id: "dashboard", label: "Dashboard" },
  { id: "plan", label: "Plan Trip" },
  { id: "explore", label: "Explore" },
  { id: "saved", label: "Saved Trips" },
  { id: "profile", label: "Travel Profile" },
];

export const Navbar: React.FC<NavbarProps> = ({
  variant = "solid",
  activeTab,
  onSelectTab,
  onGetStarted,
  profileLabel = null,
}) => {
  const [mobileOpen, setMobileOpen] = useState(false);
  const isHero = variant === "hero";

  const handleNav = (id: NavTab) => {
    setMobileOpen(false);
    onSelectTab(id);
  };

  return (
    <header className={`tm-header ${isHero ? "tm-header--hero" : "tm-header--solid"}`}>
      <div className="tm-header__inner">
        <BrandLogo variant={isHero ? "light" : "dark"} onClick={() => handleNav("home")} />

        <nav className="tm-nav tm-nav--desktop" aria-label="Primary navigation">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => handleNav(item.id)}
              className={`tm-nav__link ${isHero ? "tm-nav__link--light" : "tm-nav__link--dark"} ${
                activeTab === item.id ? "is-active" : ""
              }`}
            >
              {item.label}
            </button>
          ))}
        </nav>

        <div className="tm-header__actions">
          {isHero ? (
            <Button variant="primary" pill onClick={onGetStarted ?? (() => handleNav("plan"))}>
              Get Started
            </Button>
          ) : (
            <button
              type="button"
              className="tm-avatar"
              onClick={() => handleNav("profile")}
              title={profileLabel ? `Travel Profile: ${profileLabel}` : "Open Travel Profile"}
              aria-label="Open Travel Profile"
            >
              TM
            </button>
          )}

          <button
            type="button"
            className="tm-mobile-toggle"
            aria-label="Toggle navigation menu"
            onClick={() => setMobileOpen((prev) => !prev)}
            style={{
              color: isHero ? "#FFFFFF" : "#111827",
              borderColor: isHero ? "rgba(255,255,255,0.35)" : "var(--color-border-default)",
            }}
          >
            {mobileOpen ? <X size={20} /> : <Menu size={20} />}
          </button>
        </div>
      </div>

      {mobileOpen && (
        <div
          style={{
            position: "absolute",
            top: "64px",
            left: 0,
            right: 0,
            background: "#FFFFFF",
            borderBottom: "1px solid var(--color-border-default)",
            padding: "12px 16px",
            display: "flex",
            flexDirection: "column",
            gap: "6px",
            zIndex: 50,
            boxShadow: "var(--shadow-card-elevated)",
          }}
        >
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => handleNav(item.id)}
              className={`tm-nav__link tm-nav__link--dark ${
                activeTab === item.id ? "is-active" : ""
              }`}
              style={{ textAlign: "left", padding: "10px 8px" }}
            >
              {item.label}
            </button>
          ))}
        </div>
      )}
    </header>
  );
};

