import React from "react";
import { ArrowRight, BedDouble, CalendarCheck, MapPin, Plane } from "lucide-react";
import { Button } from "./ui/Button";
import { Navbar, type NavTab } from "./Navbar";

interface HeroLandingProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  onStartPlanning: () => void;
}

const FEATURES = [
  {
    icon: Plane,
    label: "Multi-Mode Travel\n(Flight • Train • Bus)",
  },
  {
    icon: CalendarCheck,
    label: "Smart Itinerary\n& Budgeting",
  },
  {
    icon: BedDouble,
    label: "Hotels & Stays\nRecommendations",
  },
  {
    icon: MapPin,
    label: "Places & Activities\nYou'll Love",
  },
];

export const HeroLanding: React.FC<HeroLandingProps> = ({
  activeTab,
  onSelectTab,
  onStartPlanning,
}) => {
  return (
    <section className="tm-hero" aria-label="TripMate AI Hero">
      <img
        src="/images/hero-alpine-lake.jpg"
        alt="Alpine mountain lake with a wooden boat at golden hour"
        className="tm-hero__img"
      />
      <div className="tm-hero__scrim" aria-hidden="true" />

      <Navbar
        variant="hero"
        activeTab={activeTab}
        onSelectTab={onSelectTab}
        onGetStarted={onStartPlanning}
      />

      <div className="tm-hero__content">
        <h1 className="tm-hero__headline">
          Plan Smarter Trips with
          <br />
          TripMate AI
        </h1>
        <p className="tm-hero__subhead">
          Your AI Travel Companion for personalized, budget-friendly &amp; end-to-end trip
          planning.
        </p>

        <div className="tm-hero__features">
          {FEATURES.map(({ icon: Icon, label }) => (
            <div key={label} className="tm-hero__feature">
              <Icon size={22} strokeWidth={1.9} />
              <span className="tm-hero__feature-label" style={{ whiteSpace: "pre-line" }}>
                {label}
              </span>
            </div>
          ))}
        </div>

        <div className="tm-hero__cta-wrap">
          <Button variant="hero-soft" pill onClick={onStartPlanning}>
            Plan Your Trip <ArrowRight size={18} />
          </Button>
        </div>
      </div>
    </section>
  );
};

