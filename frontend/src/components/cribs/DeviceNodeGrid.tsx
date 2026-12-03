import { useState } from "react";
import { Battery, BedDouble, Cpu, Gamepad2, KeyRound, Milk, Sparkles, Unlink, Wifi, WifiOff } from "lucide-react";
import { accountApi, ApiError, type ClaimableDeviceRecord, type UnlinkDeviceResponse } from "../../lib/api";

interface DeviceNodeGridProps {
  devices: ClaimableDeviceRecord[];
  /** Si se pasan, el Usuario Principal puede desvincular dispositivos (excepto la central). */
  accessToken?: string;
  isPrincipal?: boolean;
  onDataChanged?: () => Promise<void> | void;
  onError?: (msg: string | null) => void;
}

const NODE_META: Record<string, { label: string; badgeBg: string; Icon: typeof Cpu }> = {
  central: { label: "Unidad Central", badgeBg: "bg-teal-50 text-teal-700", Icon: Cpu },
  colchon: { label: "Colchón Sensor", badgeBg: "bg-indigo-50 text-indigo-700", Icon: BedDouble },
  movil: { label: "Móvil Colgante", badgeBg: "bg-violet-50 text-violet-700", Icon: Sparkles },
  biberon: { label: "Base Biberón", badgeBg: "bg-sky-50 text-sky-700", Icon: Milk },
  juguete: { label: "Juguete Cognitivo", badgeBg: "bg-amber-50 text-amber-700", Icon: Gamepad2 },
};

/**
 * Cuadrícula visual de los nodos Raspberry Pi Pico W asociados a una cuna (RF25).
 */
export function DeviceNodeGrid({
  devices,
  accessToken,
  isPrincipal = false,
  onDataChanged,
  onError,
}: DeviceNodeGridProps) {
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [newCode, setNewCode] = useState<UnlinkDeviceResponse | null>(null);
  const canUnlink = Boolean(accessToken) && isPrincipal;

  async function unlink(dev: ClaimableDeviceRecord) {
    if (!accessToken) {
      return;
    }
    onError?.(null);
    setBusy(true);
    try {
      const res = await accountApi.unlinkDevice(accessToken, dev.id);
      setNewCode(res);
      setConfirmingId(null);
      await onDataChanged?.();
    } catch (err) {
      onError?.(err instanceof ApiError ? err.message : "No se pudo conectar con el servidor.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      {newCode && (
        <div className="mb-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 space-y-1">
          <p className="flex items-center gap-1.5 font-semibold">
            <KeyRound className="h-4 w-4" aria-hidden="true" />
            {newCode.deviceId} quedó desvinculado
          </p>
          <p>
            Para volver a emparejarlo usa <strong>Agregar dispositivo</strong> con este código nuevo (vale 24 h, se
            muestra una sola vez):
          </p>
          <p className="font-mono text-base font-bold tracking-wider">{newCode.nuevoCodigoReclamo}</p>
          <p>Después copia el token nuevo en el secrets.py de esa Pico.</p>
          <button
            type="button"
            onClick={() => setNewCode(null)}
            className="rounded-md border border-amber-400 px-2 py-0.5 text-[11px] font-medium hover:bg-amber-100"
          >
            Ya lo anoté
          </button>
        </div>
      )}
      <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-2">
        Dispositivos de la cuna ({devices.length})
      </h4>
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 md:grid-cols-3">
        {devices.map((dev) => {
          const enLinea = dev.estado === "en_linea";
          const meta = NODE_META[dev.tipo] ?? {
            label: dev.tipo,
            badgeBg: "bg-slate-100 text-slate-700",
            Icon: Cpu,
          };
          const NodeIcon = meta.Icon;

          return (
            <div
              key={dev.id}
              className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white p-3 shadow-sm hover:border-slate-300 transition-colors"
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${meta.badgeBg}`}>
                  <NodeIcon className="h-4 w-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <p className="text-xs font-semibold text-slate-800 truncate">{meta.label}</p>
                  <p className="text-[11px] font-mono text-slate-500 truncate">
                    {dev.deviceId}
                    {dev.fwVersion ? ` · v${dev.fwVersion}` : ""}
                  </p>
                </div>
              </div>
              <div className="flex flex-col items-end gap-1 shrink-0">
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    enLinea
                      ? "bg-emerald-50 text-emerald-700"
                      : "bg-slate-100 text-slate-600"
                  }`}
                >
                  {enLinea ? (
                    <>
                      <Wifi className="h-3 w-3" aria-hidden="true" />
                      En línea
                    </>
                  ) : (
                    <>
                      <WifiOff className="h-3 w-3" aria-hidden="true" />
                      Offline
                    </>
                  )}
                </span>
                {canUnlink && dev.tipo !== "central" && (
                  confirmingId === dev.id ? (
                    <span className="flex gap-1">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void unlink(dev)}
                        className="rounded-md bg-red-600 px-1.5 py-0.5 text-[10px] font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                      >
                        {busy ? "..." : "Sí, quitar"}
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => setConfirmingId(null)}
                        className="rounded-md px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-100"
                      >
                        No
                      </button>
                    </span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirmingId(dev.id)}
                      className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10px] font-medium text-red-600 hover:bg-red-50"
                    >
                      <Unlink className="h-3 w-3" aria-hidden="true" />
                      Desvincular
                    </button>
                  )
                )}
                {dev.bateriaPct !== null && dev.bateriaPct !== undefined && (
                  <span
                    className={`inline-flex items-center gap-1 text-[10px] font-medium ${
                      dev.bateriaPct < 20 ? "text-red-600" : "text-slate-500"
                    }`}
                  >
                    <Battery className="h-3 w-3" aria-hidden="true" />
                    {dev.bateriaPct}%
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
