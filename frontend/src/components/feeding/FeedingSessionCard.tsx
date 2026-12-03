import { useEffect, useState, type FormEvent } from "react";
import { AlertTriangle, CheckCircle2, Milk, Scale, Thermometer, Timer } from "lucide-react";
import { accountApi, ApiError, type FeedingSessionRecord } from "../../lib/api";
import {
  estimateMilkMl,
  evaluateComfortBand,
  parseOptionalFiniteNumber,
} from "../../lib/formatters";

/** Masa mínima para considerar que hay un biberón sobre la base (RF37). */
const MIN_BOTTLE_MASS_G = 20;
/** Cada cuánto se consulta la lectura en vivo de la base del biberón. */
const LIVE_POLL_MS = 3000;
/** Duraciones de toma que se pueden elegir (minutos). */
const DURATION_OPTIONS_MIN = [1, 5, 10, 15, 20, 30];
const DURATION_STORAGE_KEY = "cuna_duracion_toma_min";

function readSavedDuration(): number {
  try {
    const v = Number(window.localStorage.getItem(DURATION_STORAGE_KEY));
    return DURATION_OPTIONS_MIN.includes(v) ? v : 15;
  } catch {
    return 15;
  }
}

function formatMmSs(totalSeconds: number): string {
  const s = Math.max(0, Math.round(totalSeconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

interface FeedingSessionCardProps {
  accessToken: string;
  cunaId: string;
  bebeId: string | null;
  activeProfileId: string | null;
  initialMassG: string;
  foodTempC: string;
  activeFeedingSession: FeedingSessionRecord | null;
  onInitialMassChange: (val: string) => void;
  onFoodTempChange: (val: string) => void;
  onSessionStarted: (session: FeedingSessionRecord) => Promise<void>;
  onSessionFinished: () => Promise<void>;
  onError: (msg: string | null) => void;
}

interface BottleReading {
  massG: number | null;
  tempC: number | null;
}

/**
 * Tarjeta de nutrición infantil y control de base de biberón (RF15–RF17, RF37).
 * Flujo guiado en 3 pasos que usa el peso y la temperatura que manda la base del biberón:
 * 1) poner el biberón lleno e iniciar la toma; 2) dar de comer; 3) volver a ponerlo y terminar.
 * Si la base no está conectada, se puede ingresar el peso a mano.
 */
export function FeedingSessionCard({
  accessToken,
  cunaId,
  bebeId,
  activeProfileId,
  initialMassG,
  foodTempC,
  activeFeedingSession,
  onInitialMassChange,
  onFoodTempChange,
  onSessionStarted,
  onSessionFinished,
  onError,
}: FeedingSessionCardProps) {
  const [finalMassG, setFinalMassG] = useState<string>("");
  const [isSubmittingFeeding, setIsSubmittingFeeding] = useState<boolean>(false);
  const [manualMode, setManualMode] = useState<boolean>(false);
  const [reading, setReading] = useState<BottleReading>({ massG: null, tempC: null });
  const [durationMin, setDurationMin] = useState<number>(() => readSavedDuration());
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [autoFinishTried, setAutoFinishTried] = useState<string | null>(null);

  // Reloj de la toma en curso (cuenta regresiva)
  useEffect(() => {
    if (!activeFeedingSession) {
      return;
    }
    const t = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [activeFeedingSession]);

  function changeDuration(min: number) {
    setDurationMin(min);
    try {
      window.localStorage.setItem(DURATION_STORAGE_KEY, String(min));
    } catch {
      // Sin almacenamiento: solo se pierde la preferencia.
    }
  }

  // Lectura en vivo de la base del biberón (masa_biberon_g / temp_biberon_c)
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    async function poll() {
      try {
        const live = await accountApi.getLiveCribStatus(accessToken, cunaId, controller.signal);
        if (!cancelled) {
          setReading({
            massG: live.ultimaTelemetria?.masaBiberonG ?? null,
            tempC: live.ultimaTelemetria?.tempBiberonC ?? null,
          });
        }
      } catch {
        // Sin lectura en vivo: la tarjeta sigue funcionando en modo manual.
      }
    }

    void poll();
    const timer = window.setInterval(() => void poll(), LIVE_POLL_MS);
    return () => {
      cancelled = true;
      controller.abort();
      window.clearInterval(timer);
    };
  }, [accessToken, cunaId]);

  const liveMass = reading.massG;
  const liveTemp = reading.tempC;
  const hasLiveBottle = liveMass !== null && liveMass >= MIN_BOTTLE_MASS_G;

  async function startWith(massG: number, tempC: number | null) {
    if (!bebeId) {
      onError("Primero registra un perfil de bebé y asígnalo a esta cuna (RF37).");
      return;
    }
    if (massG < MIN_BOTTLE_MASS_G) {
      onError(`El biberón debe pesar al menos ${MIN_BOTTLE_MASS_G} g para iniciar la toma.`);
      return;
    }
    onError(null);
    setIsSubmittingFeeding(true);
    try {
      const created = await accountApi.startFeedingSession(accessToken, {
        bebeId,
        masaInicialG: Math.round(massG * 10) / 10,
        tempC,
        perfilId: activeProfileId,
      });
      setFinalMassG("");
      await onSessionStarted(created);
    } catch (err) {
      if (err instanceof ApiError) {
        onError(err.message);
      }
    } finally {
      setIsSubmittingFeeding(false);
    }
  }

  async function finishWith(massG: number) {
    if (!activeFeedingSession) {
      return;
    }
    onError(null);
    setIsSubmittingFeeding(true);
    try {
      await accountApi.finishFeedingSession(accessToken, activeFeedingSession.id, {
        // El ruido de la celda puede dar unos gramos de más: nunca más que el peso inicial.
        masaFinalG: Math.round(Math.min(activeFeedingSession.masaInicialG, Math.max(0, massG)) * 10) / 10,
        perfilId: activeProfileId,
      });
      await onSessionFinished();
    } catch (err) {
      if (err instanceof ApiError) {
        onError(err.message);
      }
    } finally {
      setIsSubmittingFeeding(false);
    }
  }

  // Tiempo de la toma: al llegar a 0 se termina sola con el peso que marque la base.
  const elapsedS = activeFeedingSession ? (nowMs - new Date(activeFeedingSession.inicio).getTime()) / 1000 : 0;
  const remainingS = durationMin * 60 - elapsedS;
  const timeUp = Boolean(activeFeedingSession) && remainingS <= 0;

  useEffect(() => {
    if (!activeFeedingSession || !timeUp || manualMode || isSubmittingFeeding) {
      return;
    }
    if (autoFinishTried === activeFeedingSession.id || !hasLiveBottle || liveMass === null) {
      return;
    }
    setAutoFinishTried(activeFeedingSession.id);
    void finishWith(liveMass);
  }, [activeFeedingSession, timeUp, manualMode, isSubmittingFeeding, hasLiveBottle, liveMass, autoFinishTried]);

  function handleManualStart(e: FormEvent) {
    e.preventDefault();
    const mass = parseOptionalFiniteNumber(initialMassG);
    if (mass === null) {
      onError("Ingresa el peso del biberón lleno en gramos.");
      return;
    }
    void startWith(mass, parseOptionalFiniteNumber(foodTempC));
  }

  function handleManualFinish(e: FormEvent) {
    e.preventDefault();
    const mass = parseOptionalFiniteNumber(finalMassG);
    if (mass === null) {
      onError("Ingresa el peso del biberón al terminar, en gramos.");
      return;
    }
    void finishWith(mass);
  }

  // Temperatura mostrada: la de la base si hay lectura; si no, la escrita a mano.
  const shownTemp = liveTemp ?? parseOptionalFiniteNumber(foodTempC);
  const isTempUnsafe = shownTemp !== null && (shownTemp < 35.0 || shownTemp > 38.5);
  const bottleTempBand = evaluateComfortBand(shownTemp, 35.0, 38.5);

  const manualFinal = parseOptionalFiniteNumber(finalMassG);
  const currentFinalMass = manualMode ? manualFinal : liveMass;
  const estimatedConsumedMl =
    activeFeedingSession && currentFinalMass !== null
      ? estimateMilkMl(activeFeedingSession.masaInicialG, currentFinalMass)
      : null;

  const step = activeFeedingSession ? 2 : 1;
  const startedAt = activeFeedingSession
    ? new Date(activeFeedingSession.inicio).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Milk className="h-4 w-4 text-teal-600" aria-hidden="true" />
          <h4 className="text-xs font-semibold text-slate-900">Sesión de Alimentación (RF15–RF17 / RF37)</h4>
        </div>
        <button
          type="button"
          onClick={() => setManualMode((v) => !v)}
          className="text-[11px] font-medium text-teal-700 hover:underline"
        >
          {manualMode ? "Usar la base del biberón" : "Ingresar a mano"}
        </button>
      </div>

      {/* Lectura en vivo de la base */}
      <div className="grid grid-cols-2 gap-2">
        <div className="rounded-lg border border-slate-100 bg-slate-50 p-2.5">
          <div className="flex items-center gap-1.5 text-[11px] text-slate-600">
            <Scale className="h-3.5 w-3.5" aria-hidden="true" /> Peso en la base
          </div>
          <p className="text-base font-bold tabular-nums text-slate-900">
            {liveMass !== null ? `${liveMass.toFixed(0)} g` : "—"}
          </p>
          <p className="text-[10px] text-slate-500">
            {liveMass === null
              ? "Base del biberón sin datos"
              : hasLiveBottle
              ? "Biberón detectado"
              : "Base vacía"}
          </p>
        </div>
        <div className="rounded-lg border border-slate-100 bg-slate-50 p-2.5">
          <div className="flex items-center gap-1.5 text-[11px] text-slate-600">
            <Thermometer className="h-3.5 w-3.5" aria-hidden="true" /> Temperatura (RF16)
          </div>
          <p
            className={`text-base font-bold tabular-nums ${
              bottleTempBand.status === "ok" ? "text-emerald-700" : bottleTempBand.status === "unknown" ? "text-slate-500" : "text-amber-700"
            }`}
          >
            {shownTemp !== null ? `${shownTemp.toFixed(1)} °C` : "—"}
          </p>
          <p className="text-[10px] text-slate-500">Segura: 35.0–38.5 °C · {bottleTempBand.label}</p>
        </div>
      </div>

      {isTempUnsafe && shownTemp !== null && (
        <div className="flex items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" aria-hidden="true" />
          <span>Alerta térmica (RF16): {shownTemp.toFixed(1)} °C está fuera del rango seguro (35.0–38.5 °C).</span>
        </div>
      )}

      {/* Pasos */}
      <ol className="space-y-1 text-[11px]">
        {[
          "Pon el biberón lleno en la base: se miden peso y temperatura. Elige la duración e inicia la toma.",
          "Saca el biberón y dale de comer al bebé.",
          "Vuelve a poner el biberón en la base y detén la toma (o espera a que acabe el tiempo): se calculan los ml.",
        ].map((text, i) => {
          const n = i + 1;
          const done = step === 2 && n === 1;
          const current = (step === 1 && n === 1) || (step === 2 && n >= 2);
          return (
            <li
              key={n}
              className={`flex items-start gap-2 rounded-md px-2 py-1 ${
                current ? "bg-teal-50 text-teal-900 font-medium" : done ? "text-slate-400" : "text-slate-500"
              }`}
            >
              {done ? (
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-teal-600" aria-hidden="true" />
              ) : (
                <span className="mt-0.5 inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border border-current text-[9px]">
                  {n}
                </span>
              )}
              <span>{text}</span>
            </li>
          );
        })}
      </ol>

      {!bebeId && (
        <p className="rounded-lg bg-slate-100 p-2 text-[11px] text-slate-600">
          Para registrar tomas, primero crea un perfil de bebé y asígnalo a esta cuna.
        </p>
      )}

      {!activeFeedingSession && (
        <div className="flex items-center gap-2 text-[11px] text-slate-700">
          <Timer className="h-3.5 w-3.5 text-teal-600" aria-hidden="true" />
          <label htmlFor="feeding-duration">Duración de la toma:</label>
          <select
            id="feeding-duration"
            value={durationMin}
            onChange={(e) => changeDuration(Number(e.target.value))}
            className="rounded-md border border-slate-300 bg-white px-1.5 py-0.5 text-[11px]"
          >
            {DURATION_OPTIONS_MIN.map((m) => (
              <option key={m} value={m}>
                {m} min
              </option>
            ))}
          </select>
        </div>
      )}

      {!activeFeedingSession ? (
        manualMode ? (
          <form onSubmit={handleManualStart} className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label htmlFor="feeding-initial-mass" className="mb-0.5 block text-[11px] font-medium text-slate-700">
                  Peso del biberón lleno (g)
                </label>
                <input
                  id="feeding-initial-mass"
                  type="number"
                  step="0.5"
                  min={MIN_BOTTLE_MASS_G}
                  max="2000"
                  required
                  value={initialMassG}
                  onChange={(e) => onInitialMassChange(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
                />
              </div>
              <div>
                <label htmlFor="feeding-food-temp" className="mb-0.5 block text-[11px] font-medium text-slate-700">
                  Temperatura (°C, opcional)
                </label>
                <input
                  id="feeding-food-temp"
                  type="number"
                  step="0.1"
                  value={foodTempC}
                  onChange={(e) => onFoodTempChange(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
                />
              </div>
            </div>
            <button
              type="submit"
              disabled={!bebeId || isSubmittingFeeding}
              className="w-full rounded-xl bg-teal-600 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-teal-700 disabled:opacity-50"
            >
              {isSubmittingFeeding ? "Iniciando toma..." : "Iniciar toma"}
            </button>
          </form>
        ) : (
          <button
            type="button"
            disabled={!bebeId || !hasLiveBottle || isSubmittingFeeding}
            onClick={() => liveMass !== null && void startWith(liveMass, liveTemp)}
            className="w-full rounded-xl bg-teal-600 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-teal-700 disabled:opacity-50"
          >
            {isSubmittingFeeding
              ? "Iniciando toma..."
              : hasLiveBottle
              ? `Iniciar toma con ${liveMass!.toFixed(0)} g`
              : "Pon el biberón en la base para iniciar"}
          </button>
        )
      ) : (
        <div className="space-y-2 rounded-lg border border-teal-200 bg-teal-50/50 p-3">
          <div
            className={`flex items-center justify-between rounded-md px-2 py-1.5 text-xs font-semibold ${
              timeUp ? "bg-amber-100 text-amber-900" : "bg-white text-teal-900"
            }`}
          >
            <span className="inline-flex items-center gap-1.5">
              <Timer className="h-3.5 w-3.5" aria-hidden="true" />
              {timeUp ? "Tiempo cumplido" : "Tiempo restante"}
            </span>
            <span className="tabular-nums text-sm">{formatMmSs(remainingS)}</span>
          </div>
          {timeUp && !manualMode && !hasLiveBottle && (
            <p className="rounded-md bg-amber-50 p-2 text-[11px] text-amber-900">
              Pon el biberón en la base: la toma se cerrará sola y calculará los ml consumidos.
            </p>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-teal-900">
            <p>
              Toma en curso desde <strong>{startedAt}</strong> · Inicio: <strong>{activeFeedingSession.masaInicialG} g</strong>
            </p>
            <span className="rounded-full border border-teal-200 bg-white px-2 py-0.5 text-[11px] font-semibold text-teal-800">
              Tomó aprox.: {estimatedConsumedMl !== null ? `${estimatedConsumedMl.toFixed(1)} ml` : "—"}
            </span>
          </div>

          {manualMode ? (
            <form onSubmit={handleManualFinish} className="flex items-center gap-2">
              <input
                type="number"
                step="0.5"
                min="0"
                max={activeFeedingSession.masaInicialG}
                required
                value={finalMassG}
                onChange={(e) => setFinalMassG(e.target.value)}
                placeholder="Peso al terminar (g)"
                className="flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              />
              <button
                type="submit"
                disabled={isSubmittingFeeding}
                className="rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-teal-700 disabled:opacity-50"
              >
                {isSubmittingFeeding ? "Terminando..." : "Detener toma"}
              </button>
            </form>
          ) : (
            <button
              type="button"
              disabled={!hasLiveBottle || isSubmittingFeeding}
              onClick={() => liveMass !== null && void finishWith(liveMass)}
              className="w-full rounded-lg bg-teal-600 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-teal-700 disabled:opacity-50"
            >
              {isSubmittingFeeding
                ? "Terminando..."
                : hasLiveBottle
                ? `Detener toma con ${liveMass!.toFixed(0)} g`
                : "Vuelve a poner el biberón en la base para terminar"}
            </button>
          )}
          <p className="text-[10px] text-teal-800">ml = (peso al inicio − peso al terminar) ÷ 1.03 (densidad de la leche)</p>
        </div>
      )}
    </div>
  );
}
