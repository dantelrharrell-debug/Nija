// TEST-only composition for a future protected same-origin host. This module
// opens no listener, creates no pool, and never installs the optional schema.
import {createPgPreviewRateLimiter} from "./v515-pg-preview-rate-limit.mjs";
import {createTiq72StagingSignIn} from "./v515-staging-nija-signin.mjs";

export function createTiq72PgProtectedStaging({
  enabled=false,reviewedTestOnly=false,rateLimitPool,reviewerId,readPrivateSession,
  lookupActiveProfile,reviewStore,checkoutStore,stripe,webhookSecret
}={}){
  if(enabled!==true||reviewedTestOnly!==true) return createTiq72StagingSignIn();
  const takeRateLimit=createPgPreviewRateLimiter({reviewedTestOnly:true,pool:rateLimitPool});
  return createTiq72StagingSignIn({enabled:true,reviewerId,readPrivateSession,
    lookupActiveProfile,reviewStore,checkoutStore,stripe,webhookSecret,takeRateLimit});
}
