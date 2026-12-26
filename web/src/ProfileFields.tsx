// Profile fields: city, diet, allergens, budget and address. Used by sign-up and the Profile page.

import { ALLERGENS, CITIES, DIETS, type Diet } from "./api";

export interface ProfileForm {
  name: string;
  address_text: string;
  city: string;
  diet: Diet;
  allergens: string[];
  default_budget: number;
}

export const EMPTY_PROFILE: ProfileForm = {
  name: "", address_text: "", city: "Bengaluru", diet: "veg", allergens: [], default_budget: 500,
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
          <select value={value.city} onChange={(e) => set("city", e.target.value)}>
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
          {ALLERGENS.map((a) => (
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
    </div>
  );
}
