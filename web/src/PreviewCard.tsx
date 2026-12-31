// Preview card: what will be ordered, with "Yes, place order" and "Change something" buttons.
// The buttons only send chat messages: the server and Genie's order guard decide what actually happens.

import type { Preview } from "./api";
import { FoodPhoto, dishPhoto } from "./photos";

interface Props {
  preview: Preview;
  state: "waiting" | "placed" | "old";   // the latest preview, already ordered, or replaced by a newer one
  busy: boolean;
  onConfirm: () => void;
  onChange: () => void;
}

export function PreviewCard({ preview, state, busy, onConfirm, onChange }: Props) {
  return (
    <div className={`preview ${state}`}>
      <div className="preview-head">
        <strong>{preview.restaurant_name}</strong>
        {state === "placed" && <span className="pill green">Ordered</span>}
        {state === "old" && <span className="pill">Replaced</span>}
      </div>
      <ul>
        {preview.items.map((item) => (
          <li key={item.dish_id}>
            <span className="line-with-photo">
              <FoodPhoto src={dishPhoto(item.name)} label={item.name} className="thumb" />
              <span>
                {item.qty} × {item.name}
                {item.allergens.length > 0 && (
                  <span className="muted small"> · contains {item.allergens.join(", ").replaceAll("_", " ")}</span>
                )}
              </span>
            </span>
            <span>₹{item.line_total}</span>
          </li>
        ))}
      </ul>
      <div className="preview-total">
        <span>Total</span>
        <strong>₹{preview.total}</strong>
      </div>
      <p className="muted small">Arrives in about {preview.eta_minutes} min · {preview.address}</p>
      {preview.requires_high_value_confirmation && (
        <p className="warning">Above ₹2,000: Genie will ask you to confirm twice.</p>
      )}
      {preview.over_budget && <p className="warning">This is above your usual budget.</p>}
      {state === "waiting" && (
        <div className="preview-actions">
          <button className="primary" disabled={busy} onClick={onConfirm}>Yes, place order</button>
          <button className="ghost" disabled={busy} onClick={onChange}>Change something</button>
        </div>
      )}
    </div>
  );
}
