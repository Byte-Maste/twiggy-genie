-- Verified email addresses, emailed links (verify / password reset), and deletion with a retention period.

ALTER TABLE users ADD COLUMN email_verified_at timestamptz;       -- NULL = the address was never confirmed
ALTER TABLE users ADD COLUMN deletion_requested_at timestamptz;   -- set = deleted for the user, erased later
UPDATE users SET email_verified_at = now() WHERE google_sub IS NOT NULL;   -- Google already verified these
CREATE INDEX users_deletion_idx ON users (deletion_requested_at) WHERE deletion_requested_at IS NOT NULL;

ALTER TABLE conversations ADD COLUMN deleted_at timestamptz;      -- set = hidden from the user, erased later
CREATE INDEX conversations_deleted_idx ON conversations (deleted_at) WHERE deleted_at IS NOT NULL;

-- Links sent by email. Only the SHA-256 hash of the secret is stored; each link works once.
CREATE TABLE email_links (
    token_hash text PRIMARY KEY,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind       text NOT NULL CHECK (kind IN ('verify', 'reset')),
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX email_links_user_idx ON email_links (user_id, kind);
