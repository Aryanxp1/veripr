export type {
  ApprovalProofPayload,
  CheckLabel,
  DeviceCapabilities,
  DeviceRecord,
  ExecutionTarget,
  FindingStatus,
  HumanDecision,
  JobEvent,
  JobRecord,
  JobStatus,
  JobType,
  NotificationRecord,
  PairingCompleteResponse,
  SyncedFindingSummary,
  SyncedObservationSummary,
  SyncedRunPayload,
  VerificationState,
} from '../../../packages/shared-contracts/src/index';

export interface StoredPairingCredentials {
  cloudUrl: string;
  deviceId: string;
  ownerId: string;
  deviceToken: string;
}
