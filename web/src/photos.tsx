// Photos: one illustrative food photo per dish type (the dataset has no images).
// The photos are free-licence pictures from Wikimedia Commons, fetched by scripts/fetch_dish_photos.py into
// web/public/dishes; dishPhotos.json holds who took each one and its licence (shown on the Image credits page).

import credits from "./dishPhotos.json";

export interface PhotoCredit {
  file: string;
  author: string;
  license: string;
  source: string;
}

const DISHES = credits.dishes as Record<string, PhotoCredit>;
const CUISINES = credits.cuisines as Record<string, string>;

// "Mysore Masala Dosa (Large)" -> "Mysore Masala Dosa"
export function baseDishName(name: string): string {
  return name.replace(/\s*\(.*\)\s*$/, "").trim();
}

// The photo URL for a dish, or null if there isn't one.
export function dishPhoto(name: string): string | null {
  const credit = DISHES[baseDishName(name)];
  return credit ? `${import.meta.env.BASE_URL}dishes/${credit.file}` : null;
}

// The photo for a restaurant: its cuisine's signature dish.
export function cuisinePhoto(cuisine: string): string | null {
  const dish = CUISINES[cuisine];
  return dish ? dishPhoto(dish) : null;
}

// Every credit, for the Image credits list.
export function photoCredits(): [string, PhotoCredit][] {
  return Object.entries(DISHES).sort(([a], [b]) => a.localeCompare(b));
}

// A photo with a neutral fallback tile (the first letter) when there is no photo.
export function FoodPhoto({ src, label, className }: { src: string | null; label: string; className: string }) {
  if (!src) return <div className={`${className} photo-fallback`} aria-hidden="true">{label.charAt(0)}</div>;
  return <img className={className} src={src} alt={label} loading="lazy" decoding="async" />;
}
