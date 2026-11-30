import { canSignIn, useSession } from '../auth/SessionContext';
import { SimulationFlag } from '../components/Shell';
import { ActionError, ErrorState, LoadingState, Notice } from '../components/ui';

/** Dev-only sign-in: pick one of the fictional demo identities. */
export function SignIn() {
  const { identities, identitiesError, signIn, signingIn, signInError, reloadIdentities } = useSession();
  return (
    <div className="signin">
      <header className="signin-head">
        <span className="brand">UK Trading Terminal</span>
        <SimulationFlag />
      </header>
      <main id="main" className="signin-main">
        <h1>Sign in with a demo identity</h1>
        <Notice tone="info">
          Development-only sign-in. These identities are fictional and exist only inside the offline simulation.
          Permissions are enforced by the server; the terminal hides controls a role lacks.
        </Notice>
        {identitiesError ? <ErrorState error={identitiesError} onRetry={reloadIdentities} label="demo identities" /> : null}
        {!identitiesError && identities.length === 0 ? <LoadingState label="demo identities" /> : null}
        <ActionError error={signInError} />
        <ul className="identity-list">
          {identities.map((identity) => {
            const allowed = canSignIn(identity);
            return (
              <li key={identity.user_id}>
                <button
                  type="button"
                  className="identity-card"
                  disabled={!allowed || signingIn}
                  onClick={() => { void signIn(identity.user_id); }}
                  aria-describedby={`perm-${identity.user_id}`}
                >
                  <span className="identity-card-name">{identity.display_name}</span>
                  <span className="identity-card-id"><code>{identity.user_id}</code> · role <code>{identity.role}</code></span>
                  <span className="identity-card-accounts">{identity.accounts.join(', ') || 'no account'}</span>
                </button>
                <p id={`perm-${identity.user_id}`} className="identity-card-perms">
                  {allowed
                    ? <>Permissions: {identity.permissions.join(', ')}</>
                    : <><strong>Sign-in disabled:</strong> this identity has no <code>read</code> permission on the API ({identity.permissions.join(', ')}). The copilot runs server-side with read-only tools and can never execute.</>}
                </p>
              </li>
            );
          })}
        </ul>
      </main>
    </div>
  );
}
