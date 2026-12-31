// API: small helpers around fetch for the Twiggy REST API, plus the shapes it returns.
// The login token is kept in localStorage so a page refresh keeps you signed in.

const TOKEN_KEY = "twiggy_token";

export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export interface Profile {
  name: string;
  address_text: string;
  lat: number;
  lng: number;
  city: string;
  diet: Diet;
  allergens: string[];
  default_budget: number;
}

export interface CartLine {
  dish_id: string;
  name: string;
  qty: number;
  unit_price: number;
  line_total: number;
  veg_type: string;
  spice_level: number;
  allergens: string[];
}

export interface Cart {
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: CartLine[];
  subtotal: number;
  delivery_fee: number;
  total: number;
  eta_minutes: number | null;
  warnings: string[];
}

export interface Preview {
  confirmation_id: string;
  restaurant_name: string;
  items: CartLine[];
  total: number;
  eta_minutes: number;
  address: string;
  requires_high_value_confirmation: boolean;
  over_budget: boolean;
}

export type OrderStatus = "PLACED" | "ACCEPTED" | "PREPARING" | "OUT_FOR_DELIVERY" | "DELIVERED" | "CANCELLED";

export interface Order {
  order_id: string;
  status: OrderStatus;
  restaurant_name: string;
  items: CartLine[];
  total: number;
  eta_minutes: number;
  created_at: string;
}

// A dish the user orders often ("your usual"), re-checked by the server against today's rules.
export interface UsualDish {
  dish_id: string;
  name: string;
  restaurant_name: string;
  times_ordered: number;
  price: number;
  allowed_for_you: boolean;
}

export interface OrderHistory {
  usual: UsualDish[];
}

// Ideas for right now, from the time of day and the weather (every dish is already allowed for the user).
export interface SuggestedDish {
  dish_id: string;
  name: string;
  price: number;
  restaurant_name: string;
}

export interface Suggestions {
  local_time: string;
  meal: string;
  city: string;
  weather: { temperature_c: number; condition: string; raining: boolean } | null;
  suggestions: { title: string; reason: string; dishes: SuggestedDish[] }[];
}

// Search results (search_restaurants): restaurants with their best dishes for this user.
export interface DishSummary {
  id: string;
  name: string;
  price: number;
  veg_type: string;
  spice_level: number;
  allergens: string[];
  eta_minutes: number;
}

export interface RestaurantSummary {
  id: string;
  name: string;
  cuisine: string;
  city: string;
  rating: number;
  price_band: number;
  is_open_now: boolean;
  opens_at: string | null;
  distance_km: number;
  eta_minutes: number | null;
  matching_dishes_count: number;
  top_matches: DishSummary[];
}

export interface SearchResult {
  restaurants: RestaurantSummary[];
  note: string;
}

// A full menu (get_menu / GET /api/restaurants/{id}/menu): every dish says if this user may order it.
export interface MenuDish {
  id: string;
  name: string;
  price: number;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  rating: number;
  eta_minutes: number;
  allowed_for_you: boolean;
  blocked_reasons: string[];
}

export interface Menu {
  restaurant: { id: string; name: string; cuisine: string; city: string; rating: number; is_open_now: boolean;
                opens_at: string | null; deliverable: boolean };
  dishes: MenuDish[];
}

// A saved chat (GET /api/chat) and one read back (GET /api/chat/{id}/messages).
export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  ended: boolean;
  messages: number;
}

export interface ChatMessageOut {
  role: "user" | "genie" | "error";
  text: string;
  at: string;
}

export interface ConversationOut {
  id: string;
  ended: boolean;
  busy: boolean;   // Genie is still answering the last message
  messages: ChatMessageOut[];
}

// The account itself (GET /api/me/account).
export interface Account {
  email: string;
  email_verified: boolean;
  has_password: boolean;
  email_enabled: boolean;           // the server can send emails
  verification_required: boolean;
  retention_days: number;           // a deleted account is erased after this many days
}

export interface ApiToken {
  id: string;
  label: string;
  created_at: string;
  last_used_at: string | null;
  revoked: boolean;
}

// An error from the API, with its stable code (e.g. "POLICY_VIOLATION").
export class ApiError extends Error {
  code: string;
  status: number;
  details: Record<string, unknown> | null;   // extra facts, e.g. the name and email for PROFILE_REQUIRED

  constructor(code: string, message: string, status: number, details: Record<string, unknown> | null = null) {
    super(message);
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

// Read and write the saved login token. Storage can be blocked (private mode), so never let it throw.
export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    // storage unavailable: the token just won't survive a refresh
  }
}

// The headers every request sends: JSON, and the login token if we have one.
export function authHeaders(): Record<string, string> {
  const token = getToken();
  return {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

// What to do when the server says our login is no longer valid (App sets this: back to the sign-in page).
let onSessionExpired: (() => void) | null = null;
export function setSessionExpiredHandler(handler: (() => void) | null): void {
  onSessionExpired = handler;
}
export function sessionExpired(): void {
  if (getToken() !== null) onSessionExpired?.();
}

// Call the API. Errors come back as ApiError with the server's code and message.
export async function api<T>(path: string, options: { method?: string; body?: unknown } = {}): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method: options.method ?? "GET",
    headers: authHeaders(),
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  if (response.status === 204) return undefined as T;

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth/")) sessionExpired();
    throw new ApiError(data.code ?? "ERROR", data.message ?? response.statusText, response.status, data.details ?? null);
  }
  return data as T;
}

export const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
export const DIETS: { value: Diet; label: string }[] = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-vegetarian" },
];
export const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"];
