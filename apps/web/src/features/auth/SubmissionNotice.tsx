import type { SubmissionResult } from "./submission";

type SubmissionNoticeProps = {
  result: SubmissionResult | null;
  operation: "login" | "change-password";
};

export function SubmissionNotice({ result, operation }: SubmissionNoticeProps) {
  if (!result) return null;
  const login = operation === "login";

  if (result.ok) {
    return (
      <p className="auth-notice" role="status">
        {login ? "Signed in successfully." : "Password changed. Sign in again with your new password."}
      </p>
    );
  }

  const messages = {
    invalid_credentials: login ? "The email or password is incorrect." : "The current password is incorrect.",
    temporary_password_expired: "Your temporary password has expired. Ask an administrator to reset it.",
    rate_limited: "Too many attempts. Wait a minute and try again.",
    unavailable: login ? "Sign-in is unavailable in this build." : "Password changes are unavailable in this build.",
    service_unavailable: "Authentication is temporarily unavailable. Try again.",
    csrf_expired: "Request verification expired. Submit the form again.",
    origin_denied: "This address is not allowed to submit authentication requests.",
    unknown: login ? "Sign-in failed. Try again." : "The password change failed. Try again.",
  };

  return <p className="auth-notice auth-notice-error" role="alert">{messages[result.error]}</p>;
}
