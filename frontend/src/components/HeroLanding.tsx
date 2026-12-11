import React, { useState } from "react";
import { Calendar, Plus, Search, Users } from "lucide-react";
import { Navbar, type NavTab } from "./Navbar";

interface HeroLandingProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  onStartPlanning: (destination?: string) => void;
  profileLabel?: string | null;
}

export const HeroLanding: React.FC<HeroLandingProps> = ({
  activeTab,
  onSelectTab,
  onStartPlanning,
  profileLabel = null,
}) => {
  const [destinationInput, setDestinationInput] = useState("");
  const [dateHint, setDateHint] = useState("Start – End date");
  const [travelersLabel, setTravelersLabel] = useState("Travelers");

  const displayName =
    profileLabel && !profileLabel.startsWith("prof_") ? profileLabel : null;

  return (
    <section className="tm-hero tm-hero--centered" aria-label="TripMate AI Hero">
      <img
        src="/images/hero-alpine-lake.jpg"
        alt="Alpine mountain lake with a wooden boat at golden hour"
        className="tm-hero__img"
      />
      <div className="tm-hero__scrim tm-hero__scrim--centered" aria-hidden="true" />

      <Navbar
        variant="hero"
        activeTab={activeTab}
        onSelectTab={onSelectTab}
        onGetStarted={() => onStartPlanning(destinationInput.trim() || undefined)}
        profileLabel={profileLabel}
      />

      <div className="tm-hero__content tm-hero__content--centered">
        <h1 className="tm-hero__headline tm-hero__headline--centered">
          {displayName ? `Welcome Back, ${displayName}` : "Welcome to TripMate AI"}
        </h1>
        <p className="tm-hero__subhead tm-hero__subhead--centered">
          Review your travel preferences, track saved &amp; upcoming trips, explore personalized
          matches, and inspect itinerary or budget summaries at a glance.
        </p>

        <div className="tm-hero-searchbar">
          <div className="tm-hero-searchbar__cell">
            <Search size={15} color="#64748b" />
            <input
              type="text"
              value={destinationInput}
              onChange={(e) => setDestinationInput(e.target.value)}
              placeholder="Search Destination"
              aria-label="Search Destination"
            />
          </div>
          <div className="tm-hero-searchbar__cell">
            <Calendar size={15} color="#64748b" />
            <select
              value={dateHint}
              onChange={(e) => setDateHint(e.target.value)}
              aria-label="Trip dates"
            >
              <option value="Start – End date">Start – End date</option>
              <option value="Weekend (3 days)">Weekend (3 days)</option>
              <option value="5-Day Trip">5-Day Trip</option>
              <option value="7-Day Trip">7-Day Trip</option>
            </select>
          </div>
          <div className="tm-hero-searchbar__cell">
            <Users size={15} color="#64748b" />
            <select
              value={travelersLabel}
              onChange={(e) => setTravelersLabel(e.target.value)}
              aria-label="Travelers"
            >
              <option value="Travelers">Travelers</option>
              <option value="1 traveler, Solo">1 traveler, Solo</option>
              <option value="2 travelers">2 travelers</option>
              <option value="3 travelers">3 travelers</option>
              <option value="4+ travelers">4+ travelers</option>
            </select>
          </div>
          <button
            type="button"
            className="tm-hero-searchbar__cta"
            onClick={() => onStartPlanning(destinationInput.trim() || undefined)}
          >
            <Plus size={15} />
            Start a New Trip
          </button>
        </div>
      </div>

      <div className="tm-hero__curve" aria-hidden="true" />
    </section>
  );
};
