// Profile fields: city, diet, allergens, budget and address. Used by sign-up and the Profile page.

import { useState } from "react";
import { LocateFixed } from "lucide-react";
import { ALLERGENS, CITIES, DIETS, type Diet } from "./api";

export interface ProfileForm {
  name: string;
  address_text: string;
  city: string;
  diet: Diet;
  allergens: string[];
  default_budget: number;
  lat: number | null;   // where to deliver; null = the city centre
  lng: number | null;
}

export const EMPTY_PROFILE: ProfileForm = {
  name: "", address_text: "", city: "Bengaluru", diet: "veg", allergens: [], default_budget: 500,
  lat: null, lng: null,
};

// "tree_nut" -> "tree nut"
function allergenLabel(name: string) {
  return name.replace("_", " ");
}

export function ProfileFields({ value, onChange }: { value: ProfileForm; onChange: (next: ProfileForm) => void }) {
  // Change one field and keep the rest.
  function set<K extends keyof ProfileForm>(key: K, fieldValue: ProfileForm[K]) {
    onChange({ ...value, [key]: fieldValue });
  }

  const [locating, setLocating] = useState(false);
  const [locationNote, setLocationNote] = useState("");

  // Changing the city makes the shared location wrong, so forget it.
  function setCity(city: string) {
    setLocationNote("");
    onChange({ ...value, city, lat: null, lng: null });
  }

  // Ask the browser where the user is: distance, delivery range and ETA are measured from there.
  function shareLocation() {
    if (!navigator.geolocation) {
      setLocationNote("This browser can't share a location.");
      return;
    }
    setLocating(true);
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        setLocating(false);
        setLocationNote("Location added.");
        onChange({ ...value, lat: coords.latitude, lng: coords.longitude });
      },
      () => {
        setLocating(false);
        setLocationNote("Couldn't get your location. Allow it in the browser and try again.");
      },
      { enableHighAccuracy: true, timeout: 15000 },
    );
  }

  // Tick or untick one allergen.
  function toggleAllergen(name: string) {
    const has = value.allergens.includes(name);
    set("allergens", has ? value.allergens.filter((a) => a !== name) : [...value.allergens, name]);
  }

  return (
    <div className="fields">
      <label>
        Name
        <input value={value.name} onChange={(e) => set("name", e.target.value)} placeholder="Optional" />
      </label>
      <div className="row">
        <label>
          City
          <select value={value.city} onChange={(e) => setCity(e.target.value)}>
            {CITIES.map((c) => <option key={c}>{c}</option>)}
          </select>
        </label>
        <label>
          Diet
          <select value={value.diet} onChange={(e) => set("diet", e.target.value as Diet)}>
            {DIETS.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}
          </select>
        </label>
        <label>
          Budget (₹)
          <input type="number" min={1} value={value.default_budget}
                 onChange={(e) => set("default_budget", Number(e.target.value) || 1)} />
        </label>
      </div>
      <fieldset>
        <legend>Allergies</legend>
        <div className="chips">
          {[...ALLERGENS, ...value.allergens.filter((a) => !ALLERGENS.includes(a))].map((a) => (
            <label key={a} className={value.allergens.includes(a) ? "chip on" : "chip"}>
              <input type="checkbox" checked={value.allergens.includes(a)} onChange={() => toggleAllergen(a)} />
              {allergenLabel(a)}
            </label>
          ))}
        </div>
      </fieldset>
      <label>
        Delivery address
        <input value={value.address_text} onChange={(e) => set("address_text", e.target.value)}
               placeholder={`Leave empty for ${value.city} city centre`} />
      </label>
      <div>
        <button type="button" className="secondary small-button" onClick={shareLocation} disabled={locating}>
          <LocateFixed size={14} aria-hidden="true" /> {locating ? "Finding you…" : "Use my current location"}
        </button>
        <p className="muted small">
          {locationNote || (value.lat === null
            ? `Distance and delivery time are measured from ${value.city} city centre until you share your location.`
            : "Distance and delivery time are measured from your saved location. If your address changed, share it again.")}
        </p>
      </div>
    </div>
  );
}
