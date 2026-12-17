-- TeleOps isolated schema for Supabase Postgres (testeazycode project)
-- Run once to provision tables, indexes, private secret config, and RLS policies.

create schema if not exists teleops_internal;

create table if not exists teleops_internal.app_config (
  key text primary key,
  secret_hash text not null,
  updated_at timestamptz not null default now()
);

revoke all on schema teleops_internal from public, anon, authenticated;
revoke all on all tables in schema teleops_internal from public, anon, authenticated;

create or replace function teleops_internal.verify_server_secret()
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
declare
  provided text;
  expected_hash text;
begin
  provided := coalesce(current_setting('request.headers', true)::jsonb ->> 'x-teleops-server-secret', '');
  if provided = '' then
    return false;
  end if;

  select secret_hash into expected_hash
  from teleops_internal.app_config
  where key = 'server_secret'
  limit 1;

  if expected_hash is null then
    return false;
  end if;

  return encode(extensions.digest(convert_to(provided, 'UTF8'), 'sha256'), 'hex') = expected_hash;
end;
$$;

create table if not exists public.teleops_workspaces (
  id uuid primary key default gen_random_uuid(),
  session_key text unique not null,
  auto_approve_max_usd numeric(10, 2) not null default 50.00,
  within_return_window_days integer not null default 14,
  escalation_webhook_url text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.teleops_orders (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.teleops_workspaces(id) on delete cascade,
  order_id text not null,
  customer_id text not null,
  customer_name text not null,
  customer_handle text not null,
  sku text not null,
  item_title text not null,
  total_usd numeric(10, 2) not null,
  status text not null check (status in ('PACKING', 'IN_TRANSIT', 'DELIVERED', 'REFUNDED', 'CANCELLED')),
  courier text not null,
  tracking_code text not null,
  eta_date text not null,
  shipping_address text not null,
  vip_tier boolean not null default false,
  delivered_at timestamptz,
  created_at timestamptz not null default now(),
  unique (workspace_id, order_id)
);

create table if not exists public.teleops_threads (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.teleops_workspaces(id) on delete cascade,
  chat_id text not null,
  customer_id text not null,
  customer_name text not null,
  customer_handle text not null,
  source text not null check (source in ('simulator', 'telegram_webhook', 'telegram_polling')),
  fsm_state text not null check (fsm_state in ('NEW', 'ENRICHED', 'AUTO_RESOLVED', 'NEEDS_OPERATOR_APPROVAL', 'APPROVED_DISPATCHED', 'REJECTED_CLOSED')),
  last_order_id text,
  updated_at timestamptz not null default now(),
  created_at timestamptz not null default now(),
  unique (workspace_id, chat_id)
);

create table if not exists public.teleops_messages (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.teleops_workspaces(id) on delete cascade,
  thread_id uuid not null references public.teleops_threads(id) on delete cascade,
  role text not null check (role in ('customer', 'bot', 'operator', 'system')),
  body text not null,
  intent text,
  order_id text,
  fsm_state text,
  telegram_update_id bigint,
  telegram_message_id bigint,
  extraction_source text,
  inline_keyboard jsonb,
  created_at timestamptz not null default now()
);

create table if not exists public.teleops_hold_queue (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.teleops_workspaces(id) on delete cascade,
  thread_id uuid not null references public.teleops_threads(id) on delete cascade,
  message_id uuid references public.teleops_messages(id) on delete set null,
  order_id text,
  customer_name text not null,
  customer_handle text not null,
  intent text not null,
  gate_reason text not null,
  requested_amount_usd numeric(10, 2),
  requested_new_address text,
  financial_impact_usd numeric(10, 2) not null default 0.00,
  suggested_reply text not null,
  final_reply text,
  status text not null check (status in ('PENDING', 'APPROVED_DISPATCHED', 'REJECTED_CLOSED')),
  operator_note text,
  resolved_by text,
  resolved_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.teleops_rate_limits (
  id uuid primary key default gen_random_uuid(),
  scope_key text not null,
  window_bucket text not null,
  hit_count integer not null default 0,
  updated_at timestamptz not null default now(),
  unique (scope_key, window_bucket)
);

create table if not exists public.teleops_audit_log (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.teleops_workspaces(id) on delete cascade,
  event_type text not null,
  actor text not null,
  target_id text,
  details jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists idx_teleops_orders_ws_customer on public.teleops_orders (workspace_id, customer_id);
create index if not exists idx_teleops_threads_ws_updated on public.teleops_threads (workspace_id, updated_at desc);
create index if not exists idx_teleops_messages_thread_created on public.teleops_messages (thread_id, created_at asc);
create unique index if not exists idx_teleops_messages_update_id on public.teleops_messages (workspace_id, telegram_update_id) where telegram_update_id is not null;
create index if not exists idx_teleops_hold_ws_status on public.teleops_hold_queue (workspace_id, status, created_at desc);
create index if not exists idx_teleops_audit_ws_created on public.teleops_audit_log (workspace_id, created_at desc);

alter table public.teleops_workspaces enable row level security;
alter table public.teleops_orders enable row level security;
alter table public.teleops_threads enable row level security;
alter table public.teleops_messages enable row level security;
alter table public.teleops_hold_queue enable row level security;
alter table public.teleops_rate_limits enable row level security;
alter table public.teleops_audit_log enable row level security;

drop policy if exists teleops_workspaces_server_only on public.teleops_workspaces;
create policy teleops_workspaces_server_only on public.teleops_workspaces
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());

drop policy if exists teleops_orders_server_only on public.teleops_orders;
create policy teleops_orders_server_only on public.teleops_orders
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());

drop policy if exists teleops_threads_server_only on public.teleops_threads;
create policy teleops_threads_server_only on public.teleops_threads
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());

drop policy if exists teleops_messages_server_only on public.teleops_messages;
create policy teleops_messages_server_only on public.teleops_messages
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());

drop policy if exists teleops_hold_queue_server_only on public.teleops_hold_queue;
create policy teleops_hold_queue_server_only on public.teleops_hold_queue
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());

drop policy if exists teleops_rate_limits_server_only on public.teleops_rate_limits;
create policy teleops_rate_limits_server_only on public.teleops_rate_limits
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());

drop policy if exists teleops_audit_log_server_only on public.teleops_audit_log;
create policy teleops_audit_log_server_only on public.teleops_audit_log
  for all to anon, authenticated
  using (teleops_internal.verify_server_secret())
  with check (teleops_internal.verify_server_secret());
