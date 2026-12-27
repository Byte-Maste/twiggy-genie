// Menu card: a restaurant's full menu with photos. Dishes this user may order have an "Add" button, which asks
// Genie in the chat (the server checks diet, allergens and opening again). Blocked dishes are greyed out with
// the reason. Nothing here decides safety: "allowed_for_you" comes from the server.

import { useState } from "react";
import { Plus } from "lucide-react";
import type { Menu, MenuDish } from "./api";
import { FoodPhoto, dishPhoto } from "./photos";

const SPICE = ["not spicy", "mild", "medium", "spicy", "hot", "very hot"];
type Filter = "all" | "veg" | "cheap";
const CHEAP = 300;

// Which dishes the chosen filter keeps.
function keep(dish: MenuDish, filter: Filter): boolean {
  if (filter === "veg") return dish.veg_type === "veg";
  if (filter === "cheap") return dish.price <= CHEAP;
  return true;
}

// The server's reasons ("Mysore Masala Dosa contains peanut") on one line.
function reasonText(reasons: string[]): string {
  return reasons.map((r) => r.replaceAll("_", " ")).join(" · ") || "Not available for you";
}

interface Props {
  menu: Menu;
  busy: boolean;
  onAdd: (dish: MenuDish) => void;
}

export function MenuCard({ menu, busy, onAdd }: Props) {
  const [filter, setFilter] = useState<Filter>("all");
  const dishes = menu.dishes
    .filter((d) => keep(d, filter))
    .sort((a, b) => Number(b.allowed_for_you) - Number(a.allowed_for_you));   // what you can order first
  const allowed = menu.dishes.filter((d) => d.allowed_for_you).length;

  return (
    <div className="menu-card">
      <div className="menu-head">
        <div>
          <strong>{menu.restaurant.name}</strong>
          <span className="muted small"> · {menu.restaurant.cuisine} · ★ {menu.restaurant.rating}</span>
          <div className="muted small">{allowed} of {menu.dishes.length} dishes fit your diet and allergies</div>
        </div>
        <div className="chips" role="group" aria-label="Filter the menu">
          {(["all", "veg", "cheap"] as Filter[]).map((f) => (
            <button key={f} className={filter === f ? "chip on-blue" : "chip"} onClick={() => setFilter(f)}
                    aria-pressed={filter === f}>
              {f === "all" ? "All" : f === "veg" ? "Veg" : `Under ₹${CHEAP}`}
            </button>
          ))}
        </div>
      </div>
      <ul className="menu-list">
        {dishes.map((dish) => (
          <li key={dish.id} className={dish.allowed_for_you ? "menu-item" : "menu-item blocked"}>
            <FoodPhoto src={dishPhoto(dish.name)} label={dish.name} className="menu-photo" />
            <div className="menu-info">
              <div className="menu-name">
                <span className={`veg-dot ${dish.veg_type}`} title={dish.veg_type} aria-label={dish.veg_type} />
                {dish.name}
              </div>
              <div className="muted small">
                {SPICE[dish.spice_level] ?? `spice ${dish.spice_level}`} · ★ {dish.rating} · {dish.eta_minutes} min
              </div>
              {!dish.allowed_for_you && <div className="blocked-reason small">{reasonText(dish.blocked_reasons)}</div>}
            </div>
            <div className="menu-buy">
              <strong>₹{dish.price}</strong>
              {dish.allowed_for_you && (
                <button className="secondary small-button" disabled={busy} onClick={() => onAdd(dish)}
                        aria-label={`Add ${dish.name}`}>
                  <Plus size={14} aria-hidden="true" /> Add
                </button>
              )}
            </div>
          </li>
        ))}
        {dishes.length === 0 && <li className="muted small menu-empty">Nothing on this menu matches that filter.</li>}
      </ul>
      <p className="muted small photo-note">Photos are illustrative.</p>
    </div>
  );
}
