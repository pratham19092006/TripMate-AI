import React from "react";

export interface UnderlineTabItem<T extends string = string> {
  id: T;
  label: string;
  count?: number;
  icon?: React.ReactNode;
}

interface UnderlineTabsProps<T extends string = string> {
  tabs: UnderlineTabItem<T>[];
  activeTab: T;
  onChange: (id: T) => void;
  ariaLabel?: string;
  className?: string;
}

export function UnderlineTabs<T extends string = string>({
  tabs,
  activeTab,
  onChange,
  ariaLabel = "Section navigation",
  className = "",
}: UnderlineTabsProps<T>) {
  return (
    <div className={`tm-tabs ${className}`.trim()} role="tablist" aria-label={ariaLabel}>
      {tabs.map((tab) => {
        const isActive = tab.id === activeTab;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={isActive}
            onClick={() => onChange(tab.id)}
            className={`tm-tab ${isActive ? "is-active" : ""}`}
          >
            {tab.icon}
            <span>{tab.label}</span>
            {typeof tab.count === "number" && (
              <span className="tm-tab__count tabular-nums">{tab.count}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}

