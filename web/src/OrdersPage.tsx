// Orders page: every past order, newest first, with date, items, total and status.
// "Order again" hands Genie a message with the same dishes. The server checks them again (diet, allergens, open)
// and nothing is ordered until the user says yes to the preview.

import { useEffect, useState } from "react";
import { Package, RefreshCw, RotateCcw } from "lucide-react";
import { api, type Order } from "./api";
import { STEPS, statusLabel } from "./OrdersPanel";
import { FoodPhoto, dishPhoto } from "./photos";

const ORDERS_TO_SHOW = 50;

// "27 Dec, 1:05 pm"
function when(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

// The message Genie gets for "Order again" (dish ids make it exact).
export function orderAgainMessage(order: Order): string {
  const lines = order.items.map((i) => `${i.qty} × ${i.name} (${i.dish_id})`).join(", ");
  return `Order again from ${order.restaurant_name}: ${lines}`;
}

export function OrdersPage({ onOrderAgain }: { onOrderAgain: (message: string) => void }) {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState("");

  // Load the orders (again after a cancel or a refresh click).
  function load() {
    setError("");
    api<Order[]>(`/orders?limit=${ORDERS_TO_SHOW}`)
      .then(setOrders)
      .catch((e) => { setOrders([]); setError(e instanceof Error ? e.message : "Couldn't load your orders"); });
  }

  useEffect(load, []);

  // Cancel (the server only allows it before the kitchen starts).
  async function cancel(order: Order) {
    try {
      await api<Order>(`/orders/${order.order_id}/cancel`, { method: "POST" });
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not cancel");
    }
  }

  return (
    <div className="orders-page">
      <div className="page-head">
        <div>
          <h2>Your orders</h2>
          <p className="muted small">Everything you've ordered, newest first. "Order again" asks Genie for the same
            dishes, checked against your diet and allergies today.</p>
        </div>
        <button className="ghost" onClick={load}><RefreshCw size={16} aria-hidden="true" /> Refresh</button>
      </div>
      {error && <p className="callout danger" role="alert">{error}</p>}
      {orders === null && <div className="loading-page"><span className="spinner" /> Loading your orders…</div>}
      {orders?.length === 0 && !error && (
        <div className="empty big">
          <Package size={28} aria-hidden="true" />
          <p>No orders yet</p>
          <p className="muted small">When you order with Genie, your orders show up here.</p>
        </div>
      )}
      <ul className="order-cards">
        {orders?.map((order) => {
          const step = STEPS.indexOf(order.status);
          const cancelled = order.status === "CANCELLED";
          return (
            <li key={order.order_id} className="order-card">
              <div className="order-card-head">
                <div>
                  <strong>{order.restaurant_name}</strong>
                  <div className="muted small">{when(order.created_at)} · #{order.order_id.slice(0, 8)}</div>
                </div>
                <span className={cancelled ? "pill" : order.status === "DELIVERED" ? "pill green" : "pill blue"}>
                  {statusLabel(order.status)}
                </span>
              </div>
              <ul className="cart-lines">
                {order.items.map((item) => (
                  <li key={item.dish_id}>
                    <span className="line-with-photo">
                      <FoodPhoto src={dishPhoto(item.name)} label={item.name} className="thumb" />
                      {item.qty} × {item.name}
                    </span>
                    <span>₹{item.line_total}</span>
                  </li>
                ))}
              </ul>
              <div className="preview-total"><span>Total</span><strong>₹{order.total}</strong></div>
              {!cancelled && (
                <div className="steps" aria-hidden="true">
                  {STEPS.map((s, i) => <span key={s} className={i <= step ? "step done" : "step"} title={statusLabel(s)} />)}
                </div>
              )}
              <div className="order-card-actions">
                <button className="secondary" onClick={() => onOrderAgain(orderAgainMessage(order))}>
                  <RotateCcw size={16} aria-hidden="true" /> Order again
                </button>
                {(order.status === "PLACED" || order.status === "ACCEPTED") && (
                  <button className="link" onClick={() => cancel(order)}>Cancel order</button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
