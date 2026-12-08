# TripMate AI — Master UI Design Reference

> **Primary Visual Reference:** [`docs/master-ui-reference.jpg`](./master-ui-reference.jpg)
> Every frontend page, layout, and component in TripMate AI must adhere to the design language, visual hierarchy, and component standards established in this document.

---

## 1. Visual Identity & Aesthetic Direction

- **Brand Character**: Premium, trustworthy, human-designed travel planning agency (refined hospitality aesthetic rather than generic AI/cyberpunk dashboards).
- **Surface Philosophy**: Bright, airy off-white canvas (`#F5F6FA`) paired with crisp pure-white cards (`#FFFFFF`), hairline slate borders (`#E5E7EB`), soft diffused shadows, authentic scenic travel photography, and a single signature royal-violet accent (`#5B46F6`).
- **Avoid**: Dark neon/glow themes, heavy glassmorphism, rainbow gradients, cluttered dense tables, excessive animations, or hardcoded sample trip data.

---

## 2. Design Tokens

### Color Palette

```css
:root {
  /* Brand */
  --color-brand-primary: #5b46f6;
  --color-brand-primary-hover: #4c38e0;
  --color-brand-tint: #f1eeff;
  --color-brand-tint-border: #ddd6fe;

  /* Surfaces & Canvas */
  --color-bg-canvas: #f5f6fa;
  --color-bg-surface: #ffffff;
  --color-bg-subtle: #f8fafc;
  --color-bg-hero-scrim: linear-gradient(90deg, rgba(15, 23, 42, 0.72) 0%, rgba(15, 23, 42, 0.35) 60%, rgba(15, 23, 42, 0.15) 100%);

  /* Borders */
  --color-border-default: #e5e7eb;
  --color-border-input: #e2e8f0;
  --color-border-focus: #5b46f6;

  /* Text */
  --color-text-primary: #111827;
  --color-text-secondary: #64748b;
  --color-text-muted: #94a3b8;
  --color-text-inverse: #ffffff;

  /* Semantic & Category Accents */
  --color-success-bg: #ecfdf5;
  --color-success-border: #bbf7d0;
  --color-success-text: #15803d;
  --color-success-dot: #22c55e;

  --color-warning-bg: #fffbeb;
  --color-warning-text: #b45309;
  --color-star: #f59e0b;

  --color-error-bg: #fef2f2;
  --color-error-text: #b91c1c;

  /* Budget / Agent Category Colors */
  --color-cat-transport: #6366f1;
  --color-cat-hotels: #3b82f6;
  --color-cat-activities: #22c55e;
  --color-cat-food: #f59e0b;
  --color-cat-other: #8b5cf6;

  /* Radii */
  --radius-sm: 8px;
  --radius-md: 10px;
  --radius-lg: 14px;
  --radius-xl: 18px;
  --radius-pill: 9999px;

  /* Shadows */
  --shadow-card: 0 4px 20px rgba(15, 23, 42, 0.05);
  --shadow-card-hover: 0 8px 28px rgba(15, 23, 42, 0.08);
  --shadow-button: 0 4px 12px rgba(91, 70, 246, 0.24);
}
```

### Typography

- **Font Stack**: `'Inter', 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif`
- **Numeric Formatting**: Use `font-variant-numeric: tabular-nums` for prices, durations, ratings, and dates.
- **Scale**:
  - Hero Display: `44px–52px` (`700`, line-height `1.12`, tight tracking `-0.02em`)
  - Page Heading: `24px–28px` (`700`, line-height `1.25`)
  - Section / Dashboard Title: `18px–22px` (`600`–`700`)
  - Card Heading: `16px–18px` (`600`)
  - Body / Form Input: `14px` (`400`–`500`)
  - Metadata / Captions / Labels: `12px–13px` (`500`)

### Spacing & Layout Grid

- **Container Max Width**: `1280px` centered with `24px` desktop / `16px` mobile horizontal gutters.
- **Card Padding**: `20px–24px` (compact list cards `12px–16px`).
- **Grid Gaps**: `16px–24px` between dashboard cards; `16px` between form fields.

---

## 3. Core Reusable Component System

Build and reuse one shared UI library before implementing individual pages:

1. **AppShell & TopNav**
   - *Hero Variant*: Transparent top overlay on full-bleed landing photo; white tilted paper-plane logo + `TripMate AI`, centered links (`Home`, `Plan Trip`, `Explore`, `Saved Trips`), right violet pill `Get Started` button.
   - *Standard Variant*: `64px` white header (`1px solid #E5E7EB` bottom border), violet logo mark + dark `TripMate AI`, centered links with `2px` violet bottom indicator on the active route, right user avatar/profile menu.
2. **Buttons (`Button`)**
   - `primary`: Solid `#5B46F6`, white text, `10px` radius (or pill for hero CTAs), subtle brand shadow.
   - `secondary`: Soft lavender `#F1EEFF` surface, `#5B46F6` text (e.g., `Share`, hero `Plan Your Trip ->` white/lavender pill).
   - `ghost` / `outline`: Crisp `#FFFFFF` surface with `1px solid #E2E8F0`.
3. **Form Controls (`TextField`, `DateField`, `SelectField`, `Checkbox`)**
   - Label (`13px`, `#334155`, `500`) above `44px`-tall input (`#FFFFFF`, `1px solid #E2E8F0`, `10px` radius, leading icon `#64748B`, focus ring `2px solid rgba(91, 70, 246, 0.2)`).
4. **Surface Cards (`Card`, `StatTile`, `ImageBannerCard`)**
   - White card (`16px` radius, `1px solid #E5E7EB`, `--shadow-card`).
   - Destination banner card with rounded photo (`12px`), bottom dark scrim, white destination title, and bulleted trip metadata (`Days • Travelers • Est. Cost`).
5. **Tabs (`UnderlineTabs`)**
   - Horizontal scrollable tab bar with `2px` `#5B46F6` underline and `#5B46F6` active label (used for dashboard sections and `Flight | Train | Bus` / `Attractions | Hotels | Transport` switchers).
6. **Badges & Status Banners (`Badge`, `StatusBanner`)**
   - Soft tinted pills for trip dates, stops (`Non-stop`), category tags, and budget status banners (`#ECFDF5` mint surface + check icon).
7. **Progress & Loading Indicators (`AgentStepTracker`, `SkeletonCard`)**
   - Vertical list of agent execution steps with category icon badge, status text, and live state (`pending`, `in_progress` animated ring, `completed` green check, `error` alert) driven by real LangGraph execution events.
8. **Modals & Drawers (`Modal`)**
   - Clean centered white dialog (`18px` radius, subtle backdrop blur/scrim) for sharing trips, viewing fare details, or confirming bookings.

---

## 4. Page-by-Page Design Alignment (All 16 Views)

1. **Landing / Home Page**: Full-bleed scenic travel hero with dark left-weighted readability scrim, bold headline, concise subtitle, 4 horizontal icon feature highlights, and centered soft-white/lavender `Plan Your Trip ->` pill CTA; secondary sections below use white cards on `#F5F6FA`.
2. **Travel Planning Form**: Centered single white card (`max-width: 720px`) over a clean soft travel backdrop; 2-column grid (`From`, `To`, `Departure Date`, `Return Date`, `Travelers`, `Budget`, `Travel Preferences`, `Transport Preference`), hotel checkbox, full-width violet `Generate Trip Plan` CTA.
3. **AI Travel Planning Progress Page**: Centered progress card with circular lavender header badge, live vertical step checklist bound to LangGraph agent state updates, and unobtrusive companion illustration.
4. **Trip Overview Dashboard**: Header with route title (`Trip Plan: Origin -> Destination`), date-range pill, `Share` button, and underlined tab navigation (`Overview`, `Itinerary`, `Transport`, `Hotels`, `Activities`, `Budget`, `Map`). Two-column overview featuring destination banner + 3-tile weather/season/type summary + Trip Highlights on the left, and timeline Day-wise Itinerary on the right.
5. **Flight Comparison Page**: `Flight | Train | Bus` tab header, filter/sort controls, clean horizontal flight cards showing carrier badge, route + duration, price + stop badge, and `Book Now` / details action.
6. **Train Options Page**: Identical transport card architecture adapted for rail operators, train numbers/classes, station codes, and durations.
7. **Bus Options Page**: Identical transport card architecture adapted for bus operators, boarding/dropping times, seat types, and fares.
8. **Hotel Recommendations Page**: Clean hotel cards with landscape resort/property photography (`12px` radius), star ratings + review counts, amenities/location tags, and clear nightly rate + selection/booking action.
9. **Destination and Activities Page**: Category filter pills/tabs, attraction cards with square-rounded thumbnails, category subtitles, star ratings, and add-to-itinerary actions.
10. **Weather Information**: Compact forecast tiles matching the 3-column overview stat style (icon, temperature range, condition label from Open-Meteo), plus multi-day forecast breakdown in the dedicated/expanded view.
11. **Interactive Trip Map**: Split-view card with interactive Leaflet/OpenStreetMap canvas (violet numbered markers, dashed route polyline, bottom-left `+`/`-` zoom controls) paired with tabbed side list (`Attractions`, `Hotels`, `Transport`).
12. **Day-wise Itinerary**: Vertical violet timeline connector with circular day nodes, date/day headings, structured morning/afternoon/evening stop summaries, and right-aligned `80×56px` rounded location thumbnails.
13. **Budget Breakdown**: Donut chart with centered total estimate, right-hand color-coded category breakdown (`Transport`, `Hotels`, `Activities`, `Food`, `Others` with amounts & percentages), and bottom mint-green under-budget / amber over-budget banner.
14. **AI Chat Interface**: Compact card or slide-over panel (`TripMate AI Assistant`) with avatar header, natural-language greeting bubble, clickable lavender prompt suggestion pills, and bottom pill composer (`Type your travel plan...` + voice/mic icon + circular violet send button).
15. **Saved Trips and Trip History**: Clean list/grid cards with rounded destination thumbnail, trip title, date range, budget/status badge, and `...` action menu (open, duplicate, share, delete).
16. **User Profile and Preferences**: Clean form-card layout reusing `TextField`, `SelectField`, and `Checkbox` tokens for home city/airport, preferred currency, travel style defaults, and transport preferences.

---

## 5. Responsive Breakpoints

- **Desktop (`>= 1200px`)**: Full horizontal nav, 2-column dashboard split, split map + list panel, multi-column card grids.
- **Laptop (`992px – 1199px`)**: Slightly tighter gutters (`20px`), preserved 2-column proportions.
- **Tablet (`768px – 991px`)**: Stack dashboard left/right columns vertically; stack map above attraction list; keep 2-column planning form.
- **Mobile (`< 768px`)**: Hamburger/drawer nav, 1-column planning form, horizontally scrollable underlined tabs, stacked transport/hotel rows with full-width primary buttons.

---

## 6. Functional & Data Integrity Rules

- **Zero Hardcoded Sample Data**: Never ship static Goa/Manali/Jaipur placeholder data as live results; every field, route, price, weather metric, map marker, hotel, and itinerary item must come from backend API / LangGraph agent responses.
- **Real Execution States**: Progress steps, loading skeletons, empty states, and error banners must reflect actual backend/agent states and API availability (e.g., partial provider failures surfaced cleanly without crashing the dashboard).
- **Keyless Client Integrations**: Open-Meteo weather data, Browser Geolocation, and OpenStreetMap/Leaflet tiles operate without exposing or requiring private API keys on the frontend.

