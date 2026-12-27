// Orders panel: your recent orders, with live status pushed from the server (SSE on /api/orders/{id}/events).

import { useEffect, useRef, useState } from "react";
import { Package } from "lucide-react";
import { api, getToken, type Order, type OrderStatus } from "./api";

export const STEPS: OrderStatus[] = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const FINISHED: OrderStatus[] = ["DELIVERED", "CANCELLED"];

// "OUT_FOR_DELIVERY" -> "Out for delivery"
export function statusLabel(status: OrderStatus) {
  const text = status.toLowerCase().replaceAll("_", " ");
  return text[0].toUpperCase() + text.slice(1);
}

interface Props {
  version: number;                                         // bump to reload (after a new order)
  onStatus: (order: Order, status: OrderStatus) => void;   // a live status change
}

export function OrdersPanel({ version, onStatus }: Props) {
  const [orders, setOrders] = useState<Order[]>([]);
  const ordersRef = useRef(orders);  // the latest list, for the event listeners below
  ordersRef.current = orders;

  // Load the latest orders when the page opens and after every new order.
  useEffect(() => {
    api<Order[]>("/orders").then((list) => setOrders(list.slice(0, 5))).catch(() => {});
  }, [version]);

  // Listen for status changes of every order that isn't finished yet.
  const activeIds = orders.filter((o) => !FINISHED.includes(o.status)).map((o) => o.order_id).join(",");
  useEffect(() => {
    const token = getToken();
    if (!activeIds || !token) return;
    const sources = activeIds.split(",").map((orderId) => {
      const source = new EventSource(`/api/orders/${orderId}/events?token=${encodeURIComponent(token)}`);
      source.addEventListener("status", (event) => {
        const status = JSON.parse((event as MessageEvent).data).status as OrderStatus;
        const order = ordersRef.current.find((o) => o.order_id === orderId);
        if (order && order.status !== status) {
          onStatus(order, status);  // tell the chat once, outside the state update
          setOrders((current) => current.map((o) => (o.order_id === orderId ? { ...o, status } : o)));
        }
        if (FINISHED.includes(status)) source.close();
      });
      return source;
    });
    return () => sources.forEach((s) => s.close());
  }, [activeIds]);

  // Cancel (the server only allows it before preparation starts).
  async function cancel(order: Order) {
    try {
      const updated = await api<Order>(`/orders/${order.order_id}/cancel`, { method: "POST" });
      setOrders((current) => current.map((o) => (o.order_id === order.order_id ? { ...o, status: updated.status } : o)));
    } catch (e) {
      alert(e instanceof Error ? e.message : "Could not cancel");
    }
  }

  return (
    <section className="panel">
      <h3><Package size={16} aria-hidden="true" /> Your orders</h3>
      {orders.length === 0 && (
        <div className="empty">
          <p>No orders yet</p>
          <p className="muted small">Placed orders show up here with live status.</p>
        </div>
      )}
      {orders.map((order) => {
        const step = STEPS.indexOf(order.status);
        return (
          <div key={order.order_id} className="order">
            <div className="order-head">
              <span>{order.restaurant_name}</span>
              <span className="muted small">₹{order.total}</span>
            </div>
            <div className={order.status === "CANCELLED" ? "order-status cancelled" : "order-status"}>
              {statusLabel(order.status)}
            </div>
            {order.status !== "CANCELLED" && (
              <div className="steps">
                {STEPS.map((s, i) => <span key={s} className={i <= step ? "step done" : "step"} title={statusLabel(s)} />)}
              </div>
            )}
            {(order.status === "PLACED" || order.status === "ACCEPTED") && (
              <button className="link small" onClick={() => cancel(order)}>Cancel</button>
            )}
          </div>
        );
      })}
    </section>
  );
}
