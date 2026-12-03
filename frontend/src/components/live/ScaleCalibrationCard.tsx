import { useState } from "react";
import { CheckCircle2, Scale } from "lucide-react";
import { accountApi, ApiError } from "../../lib/api";

type ScaleDevice = "colchon" | "biberon";

interface ScaleCalibrationCardProps {
  accessToken: string;
  cunaId: string;
  /** Última masa del colchón en kg (telemetría). */
  masaColchonKg: number | null | undefined;
  /** Última masa de la base del biberón en g (telemetría). */
  masaBiberonG: number | null | undefined;
  onError: (msg: string | null) => void;
}

const DEVICES: { id: ScaleDevice; title: string; emptyHint: string; refHint: string }[] = [
  {
    id: "colchon",
    title: "Colchón",
    emptyHint: "Retira el muñeco y todo objeto del colchón.",
    refHint: "Ej. una botella de agua pesada en balanza (500 g).",
  },
  {
    id: "biberon",
    title: "Base del biberón",
    emptyHint: "Retira el biberón de la base.",
    refHint: "Ej. el biberón lleno pesado en balanza de cocina.",
  },
];

/**
 * Tara y calibración de las celdas de carga (HX711) del colchón y del biberón desde la web,
 * sin usar Thonny. La Pico guarda el resultado en su memoria.
 */
export function ScaleCalibrationCard({
  accessToken,
  cunaId,
  masaColchonKg,
  masaBiberonG,
  onError,
}: ScaleCalibrationCardProps) {
  const [knownG, setKnownG] = useState<Record<ScaleDevice, string>>({ colchon: "", biberon: "" });
  const [busy, setBusy] = useState<string | null>(null);
  const [done, setDone] = useState<Record<ScaleDevice, string | null>>({ colchon: null, biberon: null });

  function readingFor(device: ScaleDevice): string {
    if (device === "colchon") {
      return masaColchonKg === null || masaColchonKg === undefined ? "—" : `${Math.round(masaColchonKg * 1000)} g`;
    }
    return masaBiberonG === null || masaBiberonG === undefined ? "—" : `${Math.round(masaBiberonG)} g`;
  }

  async function run(device: ScaleDevice, accion: "tarar" | "calibrar") {
    onError(null);
    let pesoConocidoG: number | undefined;
    if (accion === "calibrar") {
      pesoConocidoG = Number(knownG[device].replace(",", "."));
      if (!Number.isFinite(pesoConocidoG) || pesoConocidoG < 1 || pesoConocidoG > 20000) {
        onError("Escribe el peso del objeto de referencia en gramos (por ejemplo 500).");
        return;
      }
    }
    setBusy(`${device}-${accion}`);
    try {
      await accountApi.sendScaleCommand(accessToken, cunaId, { dispositivo: device, accion, pesoConocidoG });
      setDone((prev) => ({
        ...prev,
        [device]:
          accion === "tarar"
            ? "Tara lista: ahora debería marcar 0 g (se actualiza en unos 5 s)."
            : `Calibrada con ${pesoConocidoG} g: la lectura debería acercarse a ese valor en unos 5 s.`,
      }));
    } catch (err) {
      onError(err instanceof ApiError ? err.message : "No se pudo conectar con el servidor.");
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
      <div className="flex items-center gap-2">
        <Scale className="h-4 w-4 text-teal-600" aria-hidden="true" />
        <h4 className="text-xs font-semibold text-slate-900">Calibrar básculas (colchón y biberón)</h4>
      </div>
      <p className="text-[11px] text-slate-600">
        1) Con la báscula vacía presiona <strong>Tarar</strong>. 2) Pon un objeto de peso conocido, escribe su peso y
        presiona <strong>Calibrar</strong>. El dispositivo guarda los valores aunque se reinicie.
      </p>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {DEVICES.map((d) => (
          <div key={d.id} className="rounded-lg border border-slate-100 bg-slate-50 p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-800">{d.title}</span>
              <span className="rounded-full bg-white px-2 py-0.5 text-xs font-bold tabular-nums text-slate-900 border border-slate-200">
                {readingFor(d.id)}
              </span>
            </div>

            <div className="space-y-1">
              <p className="text-[11px] text-slate-600">Paso 1: {d.emptyHint}</p>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => void run(d.id, "tarar")}
                className="w-full rounded-lg border border-teal-600 bg-white px-3 py-1.5 text-xs font-medium text-teal-700 hover:bg-teal-50 disabled:opacity-50"
              >
                {busy === `${d.id}-tarar` ? "Tarando..." : "Tarar (báscula vacía)"}
              </button>
            </div>

            <div className="space-y-1">
              <label htmlFor={`known-${d.id}`} className="block text-[11px] text-slate-600">
                Paso 2: pon el objeto y escribe su peso (g). {d.refHint}
              </label>
              <div className="flex gap-2">
                <input
                  id={`known-${d.id}`}
                  type="number"
                  min="1"
                  max="20000"
                  step="1"
                  value={knownG[d.id]}
                  onChange={(e) => setKnownG((prev) => ({ ...prev, [d.id]: e.target.value }))}
                  placeholder="500"
                  className="w-24 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs"
                />
                <button
                  type="button"
                  disabled={busy !== null || !knownG[d.id]}
                  onClick={() => void run(d.id, "calibrar")}
                  className="flex-1 rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-700 disabled:opacity-50"
                >
                  {busy === `${d.id}-calibrar` ? "Calibrando..." : "Calibrar"}
                </button>
              </div>
            </div>

            {done[d.id] && (
              <p className="flex items-start gap-1.5 text-[11px] text-emerald-700">
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                {done[d.id]}
              </p>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
