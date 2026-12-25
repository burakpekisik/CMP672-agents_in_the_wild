# Mixed-effects logistic regression: y ~ fixed + (1 | repo), binomial logit (lme4::glmer).
# Optional spec.json key "random_slope": a predictor whose effect varies by repository, (1 + predictor | repo).
# Usage: Rscript glmer_binomial.R <data.csv> <spec.json> <out.json> [retry_maxfun]
# data.csv columns: y (0/1), repo, and the predictors named in spec.json
# spec.json: {"fixed": ["author_type", ...], "factors": {"author_type": "hpr", ...}}  (factor -> reference level)
# out.json: coefficients (OR, Wald 95% CI), n, n_repos, convergence information, what was done.
suppressMessages({
  library(lme4)
  library(jsonlite)
})
args <- commandArgs(trailingOnly = TRUE)
dat <- read.csv(args[1], stringsAsFactors = FALSE)
spec <- fromJSON(args[2], simplifyVector = FALSE)
retry_maxfun <- if (length(args) >= 4) as.integer(args[4]) else 200000L

fixed <- unlist(spec$fixed)
dropped <- character(0)
for (v in fixed) {
  if (v %in% names(spec$factors)) {
    dat[[v]] <- relevel(factor(dat[[v]]), ref = spec$factors[[v]])
  }
  if (length(unique(dat[[v]])) < 2) dropped <- c(dropped, v)
}
fixed <- setdiff(fixed, dropped)
dat$repo <- factor(dat$repo)
slope <- if (is.null(spec$random_slope)) character(0) else spec$random_slope
random <- if (length(slope)) paste0("(1 + ", slope, " | repo)") else "(1 | repo)"
form <- as.formula(paste("y ~", paste(c(fixed, random), collapse = " + ")))

fit_once <- function(control) {
  warns <- character(0)
  fit <- withCallingHandlers(
    tryCatch(glmer(form, data = dat, family = binomial, control = control), error = function(e) e),
    warning = function(w) {
      warns <<- c(warns, conditionMessage(w))
      invokeRestart("muffleWarning")
    }
  )
  list(fit = fit, warnings = warns)
}
conv_messages <- function(fit) {
  m <- fit@optinfo$conv$lme4$messages
  if (is.null(m)) character(0) else as.character(m)
}
ok <- function(r) !inherits(r$fit, "error") && length(r$warnings) == 0 && length(conv_messages(r$fit)) == 0

actions <- list()
r <- fit_once(glmerControl())
actions[[1]] <- list(optimizer = "default (bobyqa nloptwrap)", ok = ok(r), warnings = as.list(r$warnings))
if (!ok(r)) {
  r2 <- fit_once(glmerControl(optimizer = "bobyqa", optCtrl = list(maxfun = retry_maxfun)))
  actions[[2]] <- list(optimizer = paste0("bobyqa, maxfun=", retry_maxfun), ok = ok(r2), warnings = as.list(r2$warnings))
  if (!inherits(r2$fit, "error")) r <- r2
}
out <- list(n = nrow(dat), n_repos = nlevels(droplevels(dat$repo)), formula = deparse(form),
            dropped_terms = as.list(dropped), attempts = actions, lme4_version = as.character(packageVersion("lme4")))
if (inherits(r$fit, "error")) {
  out$converged <- FALSE
  out$error <- conditionMessage(r$fit)
} else {
  fit <- r$fit
  out$converged <- ok(r)
  out$warnings <- as.list(r$warnings)
  out$optimizer_messages <- as.list(conv_messages(fit))
  out$singular <- isSingular(fit)
  out$repo_variance <- as.numeric(VarCorr(fit)$repo[1])
  out$log_lik <- as.numeric(logLik(fit))
  if (length(slope)) {
    vc <- VarCorr(fit)$repo
    out$slope_variance <- as.numeric(vc[2, 2])
    out$intercept_slope_corr <- as.numeric(attr(vc, "correlation")[1, 2])
  }
  cf <- summary(fit)$coefficients
  z <- qnorm(0.975)
  out$coefficients <- lapply(rownames(cf), function(nm) {
    b <- cf[nm, "Estimate"]; se <- cf[nm, "Std. Error"]
    list(term = nm, estimate = b, se = se, or = exp(b), or_lo = exp(b - z * se), or_hi = exp(b + z * se),
         p = cf[nm, "Pr(>|z|)"])
  })
}
write(toJSON(out, auto_unbox = TRUE, digits = NA, null = "null", na = "null"), args[3])
