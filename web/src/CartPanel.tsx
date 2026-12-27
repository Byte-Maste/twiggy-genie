// Cart panel: the live cart. It updates as Genie adds or changes dishes (the "cart" stream events).

import { ShoppingBag } from "lucide-react";
import type { Cart } from "./api";
import { FoodPhoto, dishPhoto } from "./photos";

const SPICE = ["not spicy", "mild", "medium", "spicy", "hot", "very hot"];

export function CartPanel({ cart }: { cart: Cart | null }) {
  if (!cart || cart.items.length === 0) {
    return (
      <section className="panel">
        <h3><ShoppingBag size={16} aria-hidden="true" /> Cart</h3>
        <div className="empty">
          <p>Your cart is empty</p>
          <p className="muted small">Ask Genie for something to eat. Dishes appear here as they're added.</p>
        </div>
      </section>
    );
  }
  return (
    <section className="panel">
      <h3><ShoppingBag size={16} aria-hidden="true" /> Cart <span className="muted small">· {cart.restaurant_name}</span></h3>
      <ul className="cart-lines">
        {cart.items.map((item) => (
          <li key={item.dish_id}>
            <FoodPhoto src={dishPhoto(item.name)} label={item.name} className="thumb" />
            <div className="cart-line-text">
              <div>{item.qty} × {item.name}</div>
              <div className="muted small">
                {item.veg_type} · {SPICE[item.spice_level] ?? item.spice_level}
                {item.allergens.length > 0 && ` · contains ${item.allergens.join(", ").replace("_", " ")}`}
              </div>
            </div>
            <span>₹{item.line_total}</span>
          </li>
        ))}
      </ul>
      <div className="preview-total">
        <span>Total</span>
        <strong>₹{cart.total}</strong>
      </div>
      {cart.eta_minutes !== null && <p className="muted small">About {cart.eta_minutes} min</p>}
      {cart.warnings.map((w) => <p key={w} className="warning small">{w}</p>)}
    </section>
  );
}
