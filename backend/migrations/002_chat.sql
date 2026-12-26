-- Genie chat history, so a conversation survives a server restart or being dropped from memory.

CREATE TABLE conversations (
    id         text PRIMARY KEY,                -- 'conv_...'
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    ended_at   timestamptz                      -- set by DELETE /api/chat/{id}; ended chats can't resume
);
CREATE INDEX conversations_user_idx ON conversations (user_id, updated_at DESC);

-- One row per message. role is user / assistant / tool, or 'error' for a turn that failed (honest state).
CREATE TABLE chat_messages (
    id              bigserial PRIMARY KEY,
    conversation_id text NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            text NOT NULL CHECK (role IN ('user', 'assistant', 'tool', 'error')),
    content         jsonb NOT NULL,             -- the whole message as the model saw it
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chat_messages_conversation_idx ON chat_messages (conversation_id, id);
