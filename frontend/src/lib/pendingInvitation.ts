/**
 * Recuerda en este navegador el token de una invitación abierta (RF02) para no
 * perderlo si el invitado tiene que crear su cuenta o confirmar el correo antes
 * de aceptarla. Solo es una comodidad local: el backend valida el token.
 */
const STORAGE_KEY = "cuna_invitacion_pendiente";

export function savePendingInvitation(token: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, token);
  } catch {
    // Almacenamiento no disponible (ventana privada estricta): se ignora.
  }
}

export function readPendingInvitation(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

export function clearPendingInvitation(): void {
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignorar
  }
}

/**
 * Acepta un enlace completo (http://.../invitacion/<token>) o solo el token y
 * devuelve el token limpio, o null si no parece válido (16–128 caracteres URL-safe).
 */
export function extractInvitationToken(input: string): string | null {
  const trimmed = input.trim();
  if (!trimmed) {
    return null;
  }
  const match = trimmed.match(/invitacion\/([^/?#\s]+)/);
  const candidate = decodeURIComponent(match ? match[1] : trimmed);
  return /^[A-Za-z0-9_\-.~]{16,128}$/.test(candidate) ? candidate : null;
}
