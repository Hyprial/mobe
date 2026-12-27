/**
 * Readable text for a failed model-catalog read (#1462). The daemon answers SERVICE_UNAVAILABLE with a
 * closed `data.reason`; other domain codes and transport failures are named by their code. The text is
 * shown as-is; nothing here retries or chooses a different request.
 */
import { ClientError, DomainError, TransportError } from '../../../../../client';

const REASONS: Readonly<Record<string, string>> = {
  'gateway-timeout': '模型网关未及时响应',
  'gateway-response': '模型网关的应答无法识别',
  'gateway-offline': '模型网关没有运行',
  'gateway-identity': '本机模型网关的身份核对失败，请核对本机 Magpie 实例和当前系统用户后手动重试',
  'gateway-discovery': '找不到本机模型网关',
  'gateway-address': '本机模型网关的地址无效',
  'directory-invalid': '模型网关返回的目录格式无法识别',
  'directory-file-error': 'Magpie 的配置文件读取失败',
  'authorization-rejected': 'Magpie 拒绝了访问请求，请核对本机网关的访问权限',
  'management-unavailable': '无法核对 Magpie 管理密钥，请检查本机的管理授权',
  'service-missing': '本机没有安装 Magpie',
  'service-unavailable': 'Magpie 服务无法启动',
  'service-manager-unavailable': 'Magpie 没有响应，请先打开 Magpie；想在登录时自动打开，可运行 magpie autostart on',
  'private-state-invalid': 'mobe 本地的模型账号记录已损坏',
  'private-state-unavailable': 'mobe 本地的模型账号记录无法读取',
  unknown: '模型服务返回了未登记的错误',
};

export const INVALID_CATALOG = '目录数据格式不符';

function reasonOf(data: unknown): string | undefined {
  if (!data || typeof data !== 'object') return undefined;
  const reason = (data as { reason?: unknown }).reason;
  return typeof reason === 'string' ? reason : undefined;
}

/** One line naming why the catalog read failed, with the wire code for diagnosis. */
export function describeCatalogFailure(error: unknown): string {
  if (error instanceof TransportError) {
    return (error.kind === 'timeout' ? '请求超时，模型网关可能响应较慢' : '无法连接本机服务') + `（${error.code}）`;
  }
  if (error instanceof DomainError) {
    const reason = reasonOf(error.data);
    const text = reason === undefined ? undefined : REASONS[reason];
    return text === undefined ? `请求被拒绝（${error.code}）` : `${text}（${reason}）`;
  }
  return error instanceof ClientError ? `请求失败（${error.code}）` : '请求失败';
}
