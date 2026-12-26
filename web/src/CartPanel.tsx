// Cart panel: the live cart. It updates as Genie adds or changes dishes (the "cart" stream events).

import type { Cart } from "./api";

const SPICE = ["not spicy", "mild", "medium", "spicy", "hot", "very hot"];

export function CartPanel({ cart }: { cart: Cart | null }) {
  if (!cart || cart.items.length === 0) {
    return (
      <section className="panel">
        <h3>Cart</h3>
        <p className="muted small">Empty. Ask Genie for something to eat.</p>
      </section>
    );
  }
  return (
    <section className="panel">
      <h3>Cart <span className="muted small">· {cart.restaurant_name}</span></h3>
      <ul className="cart-lines">
        {cart.items.map((item) => (
          <li key={item.dish_id}>
            <div>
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
