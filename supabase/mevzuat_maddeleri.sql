-- JurisPath: resmi kaynaktan (mevzuat.gov.tr) çekilen kanun maddeleri.
-- jurispath-backend/mevzuat_ingest.py bu tabloya service_role anahtarıyla yazar.
-- Supabase Dashboard > SQL Editor'da bir kez çalıştırın (tekrar çalıştırmak güvenlidir).
-- Eski kanun_maddeleri tablosuna dokunmaz.

begin;

create table if not exists public.mevzuat_maddeleri (
  id               bigint generated always as identity primary key,
  kanun_no         text        not null,
  kanun_adi        text        not null,
  madde_no         text        not null,   -- '14', '47/A', 'Geçici 1', 'Ek 2'
  madde_tur        text        not null default 'asil'
                   check (madde_tur in ('asil', 'ek', 'gecici', 'mukerrer')),
  sira             integer     not null,   -- kaynaktaki sıra
  madde_basligi    text,
  metin            text        not null,
  mulga            boolean     not null default false,
  degisiklik_notu  text,                   -- (Değişik/Ek/Mülga: ...) işaretleri ve dipnotlar
  kaynak_url       text        not null,
  cekilme_tarihi   timestamptz not null,
  content_hash     text        not null,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  constraint mevzuat_maddeleri_kanun_madde_uniq unique (kanun_no, madde_no)
);

create index if not exists mevzuat_maddeleri_aktif_idx
  on public.mevzuat_maddeleri (kanun_no, sira) where not mulga;

create or replace function public.mevzuat_maddeleri_touch()
returns trigger language plpgsql set search_path = '' as $$
begin
  new.updated_at := now();
  return new;
end $$;

drop trigger if exists mevzuat_maddeleri_touch on public.mevzuat_maddeleri;
create trigger mevzuat_maddeleri_touch before update on public.mevzuat_maddeleri
  for each row execute function public.mevzuat_maddeleri_touch();

-- Yetkiler: istemciler yalnız okur; yazma yalnız service_role (RLS'i atlar).
revoke all on public.mevzuat_maddeleri from public, anon, authenticated;
grant select on public.mevzuat_maddeleri to anon, authenticated;

alter table public.mevzuat_maddeleri enable row level security;

-- Mülga maddeler istemci sorgularında ve aramada hiç görünmez.
drop policy if exists mevzuat_maddeleri_select_yururlukte on public.mevzuat_maddeleri;
create policy mevzuat_maddeleri_select_yururlukte on public.mevzuat_maddeleri
  for select to anon, authenticated using (not mulga);

commit;
