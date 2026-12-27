// Profile page: change your city, diet, allergens, budget and address. Genie uses these on every order.

import { useState, type FormEvent } from "react";
import { api, type Profile } from "./api";
import { ProfileFields, type ProfileForm } from "./ProfileFields";
import { photoCredits } from "./photos";

export function ProfilePage({ profile, onSaved }: { profile: Profile; onSaved: (p: Profile) => void }) {
  const [form, setForm] = useState<ProfileForm>({
    name: profile.name, address_text: profile.address_text, city: profile.city, diet: profile.diet,
    allergens: profile.allergens, default_budget: profile.default_budget,
  });
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  // Save. If the city changed, drop the old coordinates so the server uses the new city's centre.
  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setNote("");
    const sameCity = form.city === profile.city;
    const body = {
      ...form,
      address_text: form.address_text || null,
      lat: sameCity ? profile.lat : null,
      lng: sameCity ? profile.lng : null,
    };
    try {
      const saved = await api<Profile>("/me/profile", { method: "PUT", body });
      onSaved(saved);
      setNote("Saved. Any open preview must be confirmed again.");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card narrow" onSubmit={save}>
      <h2>Your profile</h2>
      <p className="muted small">Genie never adds a dish that breaks your diet or contains your allergens, whatever you type.</p>
      <ProfileFields value={form} onChange={setForm} />
      {note && <p className="muted">{note}</p>}
      <button className="primary" disabled={busy}>{busy ? "Saving…" : "Save"}</button>

      {/* The food photos are other people's work under free licences: credit every one. */}
      <details className="credits">
        <summary>Image credits</summary>
        <p className="muted small">Dish photos are illustrative, from Wikimedia Commons under free licences.</p>
        <ul>
          {photoCredits().map(([dish, c]) => (
            <li key={dish} className="small">
              <strong>{dish}</strong>: {c.author}, {c.license}, <a href={c.source} target="_blank" rel="noreferrer noopener">source</a>
            </li>
          ))}
        </ul>
      </details>
    </form>
  );
}
