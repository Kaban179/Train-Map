import { effectiveBinding } from "./motion";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import MapView from "./MapView";
import {
  load,
  loadMetadata, searchJourneys, journeyDetail, activeDetail,
  geometry,
  loadObservationPage, HttpError,
  type RouteGeometry,
  type Stations,
} from "./api";
import type { ScheduleObservation } from "../../contracts/api";
import "./style.css";
type Data = Awaited<ReturnType<typeof load>>;
const reason: Record<string, string> = {
  no_data: "Нет данных",
  no_schedule: "Нет расписания",
  unresolved_match: "Маршрут не подтверждён",
  stale: "Данные устарели",
  outside_coverage: "За пределами покрытия",
  cancelled: "Рейс отменён",
  insufficient_geometry: "Маршрут не подтверждён",
  source_unavailable: "Источник недоступен",
};
const categoryName = (value: string) =>
  ({ train: "Поезд", suburban: "Электричка" })[value] || value;
const time = (v: string | null, tz: string) =>
  v
    ? new Date(v).toLocaleTimeString("ru-RU", {
        hour: "2-digit",
        minute: "2-digit",
        timeZone: tz,
      })
    : "—";
function App() {
  const [mapStations, setMapStations] = useState<Stations>({
      type: "FeatureCollection",
      features: [],
    }),
    [benchmark, setBenchmark] = useState(""),
    [scheduleRows, setScheduleRows] = useState<ScheduleObservation[]>([]),
    [scheduleLoading, setScheduleLoading] = useState(false),
    [scheduleError, setScheduleError] = useState(""),
    [observationPage, setObservationPage] = useState(0),
    [observationCursor, setObservationCursor] = useState<string | null>(null),
    [observationsOpen, setObservationsOpen] = useState(false),
    [lastSuccess, setLastSuccess] = useState(0),
    [clock, setClock] = useState(Date.now()),
    [data, setData] = useState<Data | null>(null),
    [corridorId, setCorridorId] = useState<string | undefined>(),
    [error, setError] = useState(""),
    [dark, setDark] = useState(false),
    [query, setQuery] = useState(""),
    [searchCursor, setSearchCursor] = useState<string | null>(null),
    [category, setCategory] = useState("all"),
    [onlyFav, setOnlyFav] = useState(false),
    [selected, setSelected] = useState<string | null>(null),
    [station, setStation] = useState<string | null>(null),
    [follow, setFollow] = useState(false),
    [drawerOpen, setDrawerOpen] = useState(false),
    [detailOpen, setDetailOpen] = useState(false),
    [geometries, setGeometries] = useState<Record<string, RouteGeometry>>({}),
    [favorites, setFavorites] = useState<string[]>(() => {
      try {
        const parsed: unknown = JSON.parse(
          localStorage.getItem("favorites") || "[]",
        );
        return Array.isArray(parsed)
          ? parsed.filter((x): x is string => typeof x === "string")
          : [];
      } catch {
        return [];
      }
    });
  const benchmarkCleanup = useRef<(() => void) | null>(null);
  const fixtureState = useRef<{ data: Data; geometry: RouteGeometry } | null>(
    null,
  );
  const [benchmarkRunning, setBenchmarkRunning] = useState(false);
  useEffect(() => () => benchmarkCleanup.current?.(), []);
  const refreshGeneration = useRef(0);
  const refresh = useCallback(async () => {
    const generation = ++refreshGeneration.current;
    try {
      if (
        import.meta.env.DEV &&
        new URLSearchParams(location.search).get("fixture") === "1"
      ) {
        if (!fixtureState.current) {
          const stations = await fetch("/geometry/stations.geojson").then((r) =>
            r.json(),
          );
          const { fixture } = await import("./fixture");
          const route = await fetch("/geometry/corridor.geojson").then((r) =>
            r.json(),
          );
          const sample = fixture(stations, route.geometry.coordinates);
          fixtureState.current = {...sample, data: {...sample.data, stationMetadata: []}};
        }
        const { renewFixture } = await import("./fixture");
        const f = fixtureState.current;
        const refreshed = new Date().toISOString();
        setMapStations(f.data.stations);
        setData(renewFixture(f.data, refreshed));
        setLastSuccess(Date.now());
        setGeometries({ "synthetic@test": f.geometry });
        setError("");
        return;
      }
      const d = await loadMetadata(corridorId);
      if (generation !== refreshGeneration.current) return;
      setMapStations(d.stations);
      setData(old => old && old.corridor.id === d.corridor.id ? {...d, journeys: old.journeys, positions: old.positions} : d);
      setLastSuccess(Date.now());
      setError("");
    } catch (e) {
      if (generation !== refreshGeneration.current) return;
      setError(e instanceof Error ? e.message : "Не удалось получить данные");
    }
  }, [corridorId]);
  useEffect(() => {
    fetch("/geometry/stations.geojson")
      .then((r) => r.json())
      .then(setMapStations)
      .catch(() => {});
    refresh();
    const timer = setInterval(refresh, 60000);
    return () => clearInterval(timer);
  }, [refresh]);
  useEffect(() => {
    const id = data?.corridor.id;
    if (!id || id === "test" || !observationsOpen) return;
    let alive = true,
      running = false;
    const run = async () => {
      if (running) return;
      running = true;
      setScheduleLoading(true);
      setScheduleError("");
      try {
        const page = await loadObservationPage(id);
        if (alive) { setScheduleRows(page.observations); setObservationCursor(page.next_cursor); setObservationPage(0); }
      } catch (e) {
        if (alive)
          setScheduleError(e instanceof Error ? e.message : "Ошибка загрузки");
      } finally {
        running = false;
        if (alive) setScheduleLoading(false);
      }
    };
    setScheduleRows([]);
    run();
    return () => {
      alive = false;
    };
  }, [data?.corridor.id, observationsOpen]);
  const nextObservationPage = async () => {
    const id = data?.corridor.id;
    if (!id || !observationCursor || scheduleLoading) return;
    setScheduleLoading(true); setScheduleError("");
    try {
      let page;
      try { page = await loadObservationPage(id, observationCursor); }
      catch (e) {
        if (!(e instanceof HttpError) || e.status !== 409) throw e;
        page = await loadObservationPage(id);
        setScheduleRows(page.observations); setObservationPage(0); setObservationCursor(page.next_cursor);
        return;
      }
      setScheduleRows(old => [...old, ...page.observations.filter(o => !old.some(x => x.id === o.id))]);
      setObservationCursor(page.next_cursor);
      setObservationPage(p => p + 1);
    } catch (e) { setScheduleError(e instanceof Error ? e.message : "Ошибка загрузки"); }
    finally { setScheduleLoading(false); }
  };
  useEffect(() => {
    const t = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    try {
      localStorage.setItem("favorites", JSON.stringify(favorites));
    } catch {
      /* Storage may be unavailable. */
    }
  }, [favorites]);
  useEffect(() => {
    const close = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setSelected(null);
        setStation(null);
        setFollow(false);
      }
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, []);
  useEffect(() => {
    if (!data) return;
    let cancelled = false;
    const keys = new Map<string, [string, string]>();
    for (const j of data.journeys.filter(j => j.id === selected)) {
      const b = effectiveBinding(j);
      if (b.id && b.version) keys.set(b.id + "@" + b.version, [b.id, b.version]);
    }
    for (const [key, [id, version]] of keys) {
      if (geometries[key]) continue;
      geometry(id, version)
        .then((g) => {
          if (!cancelled) setGeometries((old) => {
            const entries = Object.entries(old).filter(([existing]) => existing !== key);
            return Object.fromEntries([...entries, [key, g]].slice(-16));
          });
        })
        .catch(() => {});
    }
    return () => {
      cancelled = true;
    };
  }, [data, selected]);
  useEffect(() => {
    if (!favorites.length || !data?.corridor.id || data.corridor.id === "test") return;
    let alive = true;
    Promise.all(favorites.map(id => journeyDetail(id).catch(() => null))).then(items => {
      if (!alive) return;
      setData(old => old ? {...old, journeys: [...old.journeys, ...items.filter((j): j is NonNullable<typeof j> => !!j && !old.journeys.some(existing => existing.id === j.id))]} : old);
    });
    return () => { alive = false; };
  }, [favorites, data?.corridor.id]);
  const stationQuery = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase("ru");
    if (!normalized) return "";
    const mapped = (data?.stationMetadata || []).filter(station => station.name?.toLocaleLowerCase("ru").includes(normalized)).flatMap(station => [station.id, ...station.codes]);
    return [...new Set([...mapped, ...(data?.stations.features || []).filter(station => station.properties.name.toLocaleLowerCase("ru").includes(normalized)).map(station => station.properties.provider_code)])].join(",");
  }, [data?.stations, data?.stationMetadata, query]);
  const searchGeneration = useRef(0);
  useEffect(() => {
    if (!data?.corridor.id || data.corridor.id === "test") return;
    const generation = ++searchGeneration.current;
    const timer = setTimeout(() => {
      searchJourneys(data.corridor.id, query, undefined, stationQuery).then(result => {
        if (generation !== searchGeneration.current) return;
        setSearchCursor(result.next_cursor);
        setData(old => {
          if (!old) return old;
          const retained = old.journeys.filter(j => j.id === selected || (favorites.includes(j.id) && !result.journeys.some(x => x.id === j.id)));
          const retainedIds = new Set(retained.map(j => j.id));
          return {...old, journeys: [...result.journeys.filter(j => !retainedIds.has(j.id)), ...retained]};
        });
      }).catch(() => {});
    }, 250);
    return () => { clearTimeout(timer); ++searchGeneration.current; };
  }, [data?.corridor.id, query, stationQuery, selected]);
  useEffect(() => {
    if (!selected || data?.corridor.id === "test") return;
    let alive = true;
    const refreshSelected = () => activeDetail(selected).then(({journey, position}) => {
      if (alive) setData(old => old ? {...old, journeys: [...old.journeys.filter(j => j.id !== journey.id), journey], positions: [position]} : old);
    }).catch(() => {});
    refreshSelected();
    const timer = setInterval(refreshSelected, 10000);
    return () => { alive = false; clearInterval(timer); };
  }, [selected, data?.corridor.id]);
  const moreJourneys = () => {
    if (!searchCursor || !data) return;
    const cursor = searchCursor, generation = searchGeneration.current;
    searchJourneys(data.corridor.id, query, cursor, stationQuery).then(result => {
      if (generation !== searchGeneration.current) return;
      setSearchCursor(result.next_cursor);
      setData(old => old ? {...old, journeys: [...old.journeys, ...result.journeys.filter(j => !old.journeys.some(existing => existing.id === j.id))]} : old);
    }).catch(() => {});
  };
  const stationNames = useMemo(
    () =>
      new Map(
        [...(data?.stations.features.map((s) => [
          s.properties.provider_code,
          s.properties.name,
        ] as [string, string]) || []), ...(data?.stationMetadata || []).flatMap(s => s.name ? [s.id, ...s.codes].map(code => [code, s.name!] as [string, string]) : [])],
      ),
    [data],
  );
  const journeys = useMemo(
    () =>
      data?.journeys.filter(
        (j) =>
          (category === "all" || j.category === category) &&
          (!onlyFav || favorites.includes(j.id)) &&
          (!query ||
            [
              j.train_number,
              ...j.stops.map(
                (s) => stationNames.get(s.station_id) || s.station_id,
              ),
            ].some((x) => x.toLowerCase().includes(query.toLowerCase()))),
      ) || [],
    [data, category, onlyFav, favorites, query, stationNames],
  );
  const observations = useMemo(
    () =>
      scheduleRows.filter(
        (o) =>
          (category === "all" || o.category === category) &&
          !onlyFav &&
          (!query ||
            [
              o.train_number,
              stationNames.get(o.station_id) || o.station_id,
            ].some((x) => x.toLowerCase().includes(query.toLowerCase()))),
      ),
    [scheduleRows, category, onlyFav, query, stationNames],
  );
  useEffect(() => {
    setObservationPage(0);
  }, [query, category, onlyFav]);
  useEffect(() => {
    setObservationPage((p) =>
      Math.min(p, Math.max(0, Math.ceil(observations.length / 100) - 1)),
    );
  }, [observations.length]);
  const chosen = data?.journeys.find((j) => j.id === selected),
    snap = data?.positions.find((p) => p.journey_id === selected),
    stationFeature = data?.stations.features.find(
      (s) => s.properties.provider_code === station,
    );
  const choose = (id: string) => {
    setSelected(id);
    setDetailOpen(false);
    setStation(null);
    setFollow(false);
  };
  const selectStation = (id: string) => {
    setStation(id);
    setDetailOpen(false);
    setSelected(null);
    setFollow(false);
  };
  return (
    <main
      className={`app ${dark ? "dark" : ""} ${(drawerOpen && !chosen && !stationFeature) || (detailOpen && (chosen || stationFeature)) ? "drawer-expanded" : ""} ${chosen || stationFeature ? "has-detail" : ""}`}
    >
      {
        <MapView
          dark={dark}
          stations={mapStations}
          journeys={chosen && !journeys.some(j => j.id === chosen.id) ? [...journeys, chosen] : journeys}
          positions={data?.positions || []}
          geometries={geometries}
          selected={selected}
          follow={follow}
          offline={!!error || clock - lastSuccess > 120000}
          onFollowStop={() => setFollow(false)}
          onTrain={choose}
          onStation={selectStation}
        />
      }
      <div className="mobile-top">
        <input
          aria-label="Поиск поезда или станции"
          placeholder="Поиск поезда или станции"
          value={query}
          onFocus={() => {
            if (!chosen && !stationFeature) setDrawerOpen(true);
          }}
          onChange={(e) => {
            setQuery(e.target.value);
            setDrawerOpen(true);
          }}
        />
        <button
          className="icon"
          onClick={() => setDark(!dark)}
          aria-label="Сменить тему"
        >
          {dark ? "☀" : "☾"}
        </button>
      </div>
      <aside className={`panel ${drawerOpen ? "open" : ""}`}>
        <button
          className="drawer-toggle list-toggle"
          aria-expanded={drawerOpen}
          onClick={() => setDrawerOpen(!drawerOpen)}
        >
          <span>Рейсы · {journeys.length}</span>
          <span>{drawerOpen ? "Свернуть ⌄" : "Показать список ⌃"}</span>
        </button>
        {searchCursor && <button onClick={moreJourneys}>Загрузить ещё рейсы</button>}
        <header>
          <div>
            <small>КАРТА ДВИЖЕНИЯ</small>
            <h1>{data?.corridor.name || "Москва — Клин"}</h1>
            {data && data.corridors.length > 1 && <select aria-label="Участок" value={data.corridor.id} onChange={(e) => { setSelected(null); setFollow(false); setCorridorId(e.target.value); }}>{data.corridors.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>}
          </div>
          <button
            className="icon"
            onClick={() => setDark(!dark)}
            aria-label="Сменить тему"
          >
            {dark ? "☀" : "☾"}
          </button>
        </header>
        <p className="subtitle">Поезда и электрички на карте</p>
        {import.meta.env.DEV &&
          new URLSearchParams(location.search).get("fixture") === "1" && (
            <div className="notice">
              ТЕСТОВЫЕ ДАННЫЕ · 1000 маркеров{" "}
              <button
                disabled={benchmarkRunning}
                onClick={() => {
                  if (journeys.length !== 1000) {
                    setBenchmark(
                      "Сбросьте поиск и фильтры, чтобы показать все 1000 маркеров.",
                    );
                    return;
                  }
                  benchmarkCleanup.current?.();
                  setBenchmarkRunning(true);
                  setBenchmark("Измерение 30 секунд…");
                  const start = performance.now(),
                    bins = Array(30).fill(0) as number[];
                  let foreground = !document.hidden,
                    tilesReady = false,
                    markerCount = 0,
                    countStable = true;
                  const count = (event: Event) => {
                    if ((event as CustomEvent<number>).detail !== 1000)
                      countStable = false;
                    const i = Math.floor((performance.now() - start) / 1000);
                    if (i >= 0 && i < 30) bins[i]++;
                  };
                  const visibility = () => {
                    if (document.hidden) foreground = false;
                  };
                  const ready = (e: Event) => {
                    const detail = (
                      e as CustomEvent<{ ready: boolean; markerCount: number }>
                    ).detail;
                    tilesReady = detail.ready;
                    markerCount = detail.markerCount;
                  };
                  window.addEventListener("map-benchmark-frame", count);
                  window.addEventListener("map-benchmark-ready", ready);
                  document.addEventListener("visibilitychange", visibility);
                  const timer = window.setTimeout(() => {
                    const duration = (performance.now() - start) / 1000;
                    const frames = bins.reduce((a, b) => a + b, 0);
                    benchmarkCleanup.current?.();
                    benchmarkCleanup.current = null;
                    setBenchmarkRunning(false);
                    setBenchmark(
                      !countStable
                        ? "Число маркеров изменилось во время теста. Сбросьте фильтры и повторите."
                        : `Среднее: ${(frames / duration).toFixed(1)} FPS · минимум за секунду: ${Math.min(...bins)} FPS · ${duration.toFixed(1)} с · кадров: ${frames} · marker_count: ${markerCount} · плитки загружены: ${tilesReady ? "да" : "нет"} · вкладка активна: ${foreground ? "да" : "нет"} · окно: ${window.innerWidth}×${window.innerHeight} · ${navigator.userAgent}`,
                    );
                  }, 30000);
                  benchmarkCleanup.current = () => {
                    clearTimeout(timer);
                    window.removeEventListener("map-benchmark-frame", count);
                    window.removeEventListener("map-benchmark-ready", ready);
                    document.removeEventListener(
                      "visibilitychange",
                      visibility,
                    );
                    window.dispatchEvent(new Event("map-benchmark-stop"));
                  };
                  window.dispatchEvent(new Event("map-benchmark-start"));
                  if (!tilesReady || markerCount !== 1000) {
                    benchmarkCleanup.current?.();
                    benchmarkCleanup.current = null;
                    setBenchmarkRunning(false);
                    setBenchmark(
                      markerCount !== 1000
                        ? "Пока на карте не 1000 маркеров. Сбросьте фильтры и повторите после загрузки карты."
                        : "Карта ещё загружается. Дождитесь тайлов и повторите измерение.",
                    );
                  }
                }}
              >
                Измерить FPS
              </button>
              <div>
                {benchmark.startsWith("Среднее:")
                  ? benchmark.split(" · ").slice(0, 2).join(" · ")
                  : benchmark}
              </div>
              {benchmark.startsWith("Среднее:") && (
                <details>
                  <summary>Подробности измерения</summary>
                  <div className="benchmark-diagnostics">{benchmark}</div>
                </details>
              )}
              {benchmark.startsWith("Среднее:") && (
                <button
                  onClick={() => {
                    const blob = new Blob([benchmark], {
                      type: "text/plain;charset=utf-8",
                    });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = "train-map-fps.txt";
                    a.click();
                    URL.revokeObjectURL(url);
                  }}
                >
                  Скачать результат
                </button>
              )}
            </div>
          )}
        <input
          className="desktop-search"
          placeholder="Поиск поезда или станции"
          aria-label="Поиск поезда или станции"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="filters">
          <select
            aria-label="Категория"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
          >
            <option value="all">Все поезда</option>
            {[
              ...new Set([
                ...(data?.journeys.map((j) => j.category) || []),
                ...scheduleRows.map((o) => o.category),
              ]),
            ].map((c) => (
              <option key={c} value={c}>
                {categoryName(c)}
              </option>
            ))}
          </select>
          <button
            className={onlyFav ? "active" : ""}
            onClick={() => setOnlyFav(!onlyFav)}
          >
            ☆ Избранное
          </button>
        </div>
        {data && clock - lastSuccess > 120000 && (
          <div className="notice">
            Нет свежего ответа API. Движение остановлено.
          </div>
        )}
        {error && (
          <div className="notice">
            {error}.{" "}
            {data
              ? "Показаны последние полученные данные."
              : "Проверьте подключение к локальному API."}{" "}
            <button onClick={refresh}>Повторить</button>
          </div>
        )}
        <div className="status">
          <span className="dot" />
          {import.meta.env.DEV &&
          new URLSearchParams(location.search).get("fixture") === "1"
            ? "Синтетические данные · тест"
            : "Расписание Яндекса · расчётная позиция"}
          {data?.status.sources.some((s) => s.failure_reason)
            ? " · не удалось обновить расписание"
            : data?.status.sources.some((s) => s.state === "stale")
            ? " · данные устарели"
            : ""}
        </div>
        {data?.status.coverage.filter((c) => c.corridor_id === data.corridor.id).map((c, i) => (
          <div className="coverage" key={i}>
            Покрытие: {c.state}
            {c.explanation ? " · " + c.explanation : ""}
          </div>
        ))}
        <div className="listhead">
          <b>Рейсы</b>
          <span>{journeys.length}</span>
        </div>
        <div className="list">
          {!data && !error && <p>Загрузка…</p>}
          {data && journeys.length === 0 && <p>Рейсы не найдены</p>}
          {journeys.map((j) => {
            const p = data?.positions.find((x) => x.journey_id === j.id);
            return (
              <button
                className={"train " + (selected === j.id ? "selected" : "")}
                key={j.id}
                onClick={() => choose(j.id)}
              >
                <span className="train-dot" />
                <span className="train-text">
                  <b>
                    № {j.train_number} · {j.service_date}
                  </b>
                  <small>
                    {stationNames.get(j.stops[0]?.station_id) ||
                      j.stops[0]?.station_id}{" "}
                    →{" "}
                    {stationNames.get(j.stops.at(-1)?.station_id || "") ||
                      j.stops.at(-1)?.station_id}
                  </small>
                  <small>
                    {p?.coordinates
                      ? "Расчёт по расписанию"
                      : reason[p?.missing_reason || "no_data"]}
                  </small>
                </span>
                <span>{favorites.includes(j.id) ? "★" : "›"}</span>
              </button>
            );
          })}
          {data?.corridor.id !== "test" && (
            <details
              className="observations"
              onToggle={(e) => setObservationsOpen(e.currentTarget.open)}
            >
              <summary>
                Расписание станций · {observations.length} записей{" "}
                {scheduleLoading ? "· загрузка…" : ""}{" "}
                {scheduleError ? "· ошибка загрузки" : ""}
              </summary>
              {scheduleError && (
                <p className="notice">
                  Ошибка загрузки расписаний станций: {scheduleError}. Показаны
                  доступные записи.
                </p>
              )}
              {observationsOpen &&
                observations
                  .slice(observationPage * 100, (observationPage + 1) * 100)
                  .map((o) => (
                    <div className="observation" key={o.id}>
                      <b>
                        № {o.train_number} · {categoryName(o.category)}
                      </b>
                      <span>
                        {stationNames.get(o.station_id) || o.station_id} ·{" "}
                        {o.query_event === "arrival"
                          ? "прибытие"
                          : "отправление"}
                        :{" "}
                        {(() => {
                          const v =
                            o.query_event === "arrival"
                              ? o.arrival_utc
                              : o.departure_utc;
                          return v
                            ? new Date(v).toLocaleString("ru-RU", {
                                timeZone: "Europe/Moscow",
                                dateStyle: "short",
                                timeStyle: "short",
                              })
                            : "время неизвестно";
                        })()}
                      </span>
                      <small>
                        {o.linked_journey_id
                          ? "Сопоставлено с рейсом"
                          : "Рейс не сопоставлен · позиция неизвестна"}{" "}
                        · дата запроса: {o.query_date} · Яндекс Расписания
                      </small>
                    </div>
                  ))}
              {observationsOpen && (observations.length > 0 || observationCursor) && (
                <div className="observation-pages">
                  <button
                    disabled={observationPage === 0}
                    onClick={() => setObservationPage((p) => p - 1)}
                  >
                    Назад
                  </button>
                  <span>
                    {" "}
                    {observationPage * 100 + 1}–
                    {Math.min((observationPage + 1) * 100, observations.length)}{" "}
                    из {observations.length}{" "}
                  </span>
                  <button
                    disabled={
                      scheduleLoading || ((observationPage + 1) * 100 >= observations.length && !observationCursor)
                    }
                    onClick={() => (observationPage + 1) * 100 < observations.length ? setObservationPage(p => p + 1) : void nextObservationPage()}
                  >
                    Далее
                  </button>
                </div>
              )}
            </details>
          )}
        </div>
        <footer>
          Данные: Яндекс Расписания · карта: OpenFreeMap / © OpenStreetMap
          contributors
        </footer>
      </aside>
      {(chosen || stationFeature) && (
        <section className={`detail ${detailOpen ? "open" : ""}`}>
          <button
            className="close"
            onClick={() => {
              setSelected(null);
              setStation(null);
              setFollow(false);
            }}
            aria-label="Закрыть карточку"
          >
            ×
          </button>
          <button
            className="drawer-toggle detail-toggle"
            aria-expanded={detailOpen}
            onClick={() => setDetailOpen(!detailOpen)}
          >
            {detailOpen ? "Свернуть ⌄" : "Подробнее ⌃"}
          </button>
          {chosen ? (
            <>
              <small>ПОЕЗД ПО РАСПИСАНИЮ</small>
              <h2>№ {chosen.train_number}</h2>
              <p className="detail-extra">
                {categoryName(chosen.category)} · {chosen.service_date}
              </p>
              <p className="estimate">
                {snap?.coordinates
                  ? "Расчётная позиция по расписанию"
                  : reason[snap?.missing_reason || "no_data"]}
                {snap?.stale ||
                (snap && clock - Date.parse(snap.calculated_at) > 120000) ||
                !!error
                  ? " · данные устарели, движение остановлено"
                  : ""}
              </p>
              <div className="actions">
                <button
                  className="favorite-action"
                  onClick={() =>
                    setFavorites(
                      favorites.includes(chosen.id)
                        ? favorites.filter((x) => x !== chosen.id)
                        : [...favorites, chosen.id],
                    )
                  }
                >
                  {favorites.includes(chosen.id)
                    ? "★ В избранном"
                    : "☆ В избранное"}
                </button>
                <button
                  disabled={!snap?.coordinates}
                  className={follow ? "active" : ""}
                  onClick={() => setFollow(!follow)}
                >
                  {follow ? "Следование включено · масштаб до 16" : "Следить"}
                </button>
              </div>
              <div className="detail-extra">
                <p>Задержка: нет данных</p>
                <p>
                  {import.meta.env.DEV &&
                  new URLSearchParams(location.search).get("fixture") === "1"
                    ? "Синтетическая проверка"
                    : "Источник: Яндекс Расписания"}{" "}
                  · получено:{" "}
                  {snap?.source_received_at
                    ? new Date(snap.source_received_at).toLocaleString("ru-RU")
                    : "нет данных"}
                </p>
                <h3>Остановки</h3>
                <div className="stops">
                  {chosen.stops.map((s) => (
                    <button
                      key={s.sequence}
                      onClick={() => selectStation(s.station_id)}
                    >
                      <span>
                        {stationNames.get(s.station_id) || s.station_id}
                      </span>
                      <span>
                        {time(s.arrival_utc, s.timezone)} /{" "}
                        {time(s.departure_utc, s.timezone)}
                      </span>
                    </button>
                  ))}
                </div>
                <small>Прибытие / отправление · местное время</small>
              </div>
            </>
          ) : (
            <>
              <small>СТАНЦИЯ</small>
              <h2>{stationFeature?.properties.name}</h2>
              <div className="detail-extra">
                <p>
                  Координаты: {stationFeature?.properties.coordinate_source}
                </p>
                <h3>Рейсы через станцию</h3>
                <div className="stops">
                  {data?.journeys
                    .filter((j) =>
                      j.stops.some((s) => s.station_id === station),
                    )
                    .map((j) => (
                      <button key={j.id} onClick={() => choose(j.id)}>
                        № {j.train_number} <span>›</span>
                      </button>
                    ))}
                </div>
              </div>
            </>
          )}
        </section>
      )}
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
