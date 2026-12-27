// Restaurant cards: Genie's search results as cards with a photo, rating, delivery time and the best dishes for
// this user. "View menu" opens the full menu right here (GET /api/restaurants/{id}/menu, no AI call needed).
// The restaurant's own description is not shown: it's untrusted text from the data.

import { useState } from "react";
import { Bike, ChevronDown, ChevronUp, Star } from "lucide-react";
import { api, type Menu, type MenuDish, type SearchResult } from "./api";
import { MenuCard } from "./MenuCard";
import { FoodPhoto, cuisinePhoto, dishPhoto } from "./photos";

interface Props {
  result: SearchResult;
  busy: boolean;
  onAdd: (dish: MenuDish, restaurantName: string) => void;
}

export function RestaurantCards({ result, busy, onAdd }: Props) {
  const [openId, setOpenId] = useState<string | null>(null);
  const [menus, setMenus] = useState<Record<string, Menu>>({});
  const [loading, setLoading] = useState<string | null>(null);
  const [error, setError] = useState("");

  // Show or hide one restaurant's menu (loaded once, then kept).
  async function toggleMenu(id: string) {
    setError("");
    if (openId === id) { setOpenId(null); return; }
    setOpenId(id);
    if (menus[id]) return;
    setLoading(id);
    try {
      const menu = await api<Menu>(`/restaurants/${encodeURIComponent(id)}/menu`);
      setMenus((m) => ({ ...m, [id]: menu }));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't load the menu");
    } finally {
      setLoading(null);
    }
  }

  if (result.restaurants.length === 0) return null;
  const open = result.restaurants.find((r) => r.id === openId);

  return (
    <div className="results">
      <div className="restaurant-grid">
        {result.restaurants.map((r) => {
          const photo = r.top_matches[0] ? dishPhoto(r.top_matches[0].name) ?? cuisinePhoto(r.cuisine) : cuisinePhoto(r.cuisine);
          return (
            <article key={r.id} className={openId === r.id ? "restaurant-card active" : "restaurant-card"}>
              <FoodPhoto src={photo} label={r.cuisine} className="restaurant-photo" />
              <div className="restaurant-body">
                <div className="restaurant-title">
                  <strong>{r.name}</strong>
                  <span className="rating"><Star size={12} aria-hidden="true" /> {r.rating}</span>
                </div>
                <div className="muted small">
                  {r.cuisine} · <Bike size={12} aria-hidden="true" /> {r.eta_minutes ?? "?"} min · {r.distance_km.toFixed(1)} km
                </div>
                {!r.is_open_now && <span className="pill">Opens {r.opens_at ?? "later"}</span>}
                <ul className="top-dishes">
                  {r.top_matches.slice(0, 3).map((d) => (
                    <li key={d.id}><span>{d.name}</span><span>₹{d.price}</span></li>
                  ))}
                </ul>
                <button className="secondary wide small-button" onClick={() => toggleMenu(r.id)} aria-expanded={openId === r.id}>
                  {openId === r.id ? <ChevronUp size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
                  {openId === r.id ? "Hide menu" : `View menu (${r.matching_dishes_count} for you)`}
                </button>
              </div>
            </article>
          );
        })}
      </div>
      {error && <p className="callout danger" role="alert">{error}</p>}
      {open && loading === open.id && <div className="loading-page small"><span className="spinner" /> Loading the menu…</div>}
      {open && menus[open.id] && (
        <MenuCard menu={menus[open.id]} busy={busy} onAdd={(dish) => onAdd(dish, open.name)} />
      )}
    </div>
  );
}
