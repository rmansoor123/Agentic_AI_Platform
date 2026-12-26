ALTER TABLE memories ADD COLUMN status text NOT NULL DEFAULT 'active' CHECK (status IN ('proposed','active'));
