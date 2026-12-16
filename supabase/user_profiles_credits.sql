-- JurisPath: kredileri istemciden korur.
-- Supabase Dashboard > SQL Editor'da bir kez, tamamını birlikte çalıştırın (tekrar çalıştırmak güvenlidir).

begin;

-- 1. credits sütunu: varsayılan 5, boş veya negatif olamaz
update public.user_profiles set credits = 0 where credits is null or credits < 0;
alter table public.user_profiles alter column credits set default 5;
alter table public.user_profiles alter column credits set not null;
alter table public.user_profiles drop constraint if exists user_profiles_credits_nonneg;
alter table public.user_profiles add constraint user_profiles_credits_nonneg check (credits >= 0);

-- 2. Sütun yetkileri: istemci credits yazamaz, satır silemez
--    (silebilseydi profili yeniden oluşturup tekrar 5 kredi alırdı)
revoke insert, update, delete, truncate on public.user_profiles from public, anon, authenticated;
revoke insert (credits), update (credits) on public.user_profiles from public, anon, authenticated;
grant select on public.user_profiles to authenticated;
grant insert (id, full_name, email) on public.user_profiles to authenticated;
grant update (full_name, email) on public.user_profiles to authenticated;

-- 3. RLS: herkes yalnızca kendi satırı
alter table public.user_profiles enable row level security;

drop policy if exists user_profiles_select_own on public.user_profiles;
create policy user_profiles_select_own on public.user_profiles
  for select to authenticated using ((select auth.uid()) = id);

drop policy if exists user_profiles_insert_own on public.user_profiles;
create policy user_profiles_insert_own on public.user_profiles
  for insert to authenticated with check ((select auth.uid()) = id);

drop policy if exists user_profiles_update_own on public.user_profiles;
create policy user_profiles_update_own on public.user_profiles
  for update to authenticated
  using ((select auth.uid()) = id) with check ((select auth.uid()) = id);

-- 4. Atomik kredi düşme. Kalan bakiyeyi döndürür; bakiye yetmezse NULL.
--    Yalnızca çağıranın kendi bakiyesini azaltabilir.
create or replace function public.deduct_credits(p_amount integer)
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_remaining integer;
begin
  if p_amount is null or p_amount <= 0 then
    raise exception 'invalid amount';
  end if;

  update public.user_profiles
     set credits = credits - p_amount
   where id = auth.uid()
     and credits >= p_amount
  returning credits into v_remaining;

  return v_remaining;
end;
$$;

revoke all on function public.deduct_credits(integer) from public, anon;
grant execute on function public.deduct_credits(integer) to authenticated;

commit;

-- Kontrol: aşağıdakilerden başka (eski, daha geniş) politika varsa inceleyip silin.
select policyname, cmd, roles, qual, with_check
  from pg_policies
 where schemaname = 'public' and tablename = 'user_profiles';
