import { useState } from "react";
import AirportPanel from "./components/AirportPanel";

const views = [
  ["logic", "逻辑视图"],
  ["fleet", "飞机机群"],
  ["support", "保障系统"],
];

export default function App() {
  const [activeView, setActiveView] = useState("logic");

  const navigation = (
    <nav className="airport-view-tabs" aria-label="机场模型视图" role="tablist" onKeyDown={(event) => {
      const current = views.findIndex(([id]) => id === activeView);
      const next = event.key === "ArrowRight" ? (current + 1) % views.length
        : event.key === "ArrowLeft" ? (current + views.length - 1) % views.length
          : event.key === "Home" ? 0 : event.key === "End" ? views.length - 1 : -1;
      if (next >= 0) {
        event.preventDefault();
        const [id] = views[next];
        setActiveView(id);
        requestAnimationFrame(() => document.getElementById(`airport-tab-${id}`)?.focus());
      }
    }}>
      {views.map(([id, label]) => (
        <button
          key={id}
          id={`airport-tab-${id}`}
          type="button"
          role="tab"
          aria-selected={activeView === id}
          aria-controls="airport-view-panel"
          tabIndex={activeView === id ? 0 : -1}
          onClick={() => setActiveView(id)}
        >
          {label}
        </button>
      ))}
    </nav>
  );

  return (
    <div className="app-shell" data-view="airport">
      <AirportPanel activeView={activeView} navigation={navigation} />
    </div>
  );
}
