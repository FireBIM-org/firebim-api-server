<#-- auth.<domain>/: a link to the account console of the firebim realm, which asks for sign-in. The admin user comes
     from KC_BOOTSTRAP_ADMIN_* or bootstrap-admin, so the stock page's form for creating one is left out. -->
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>FireBIM account</title>
    <link rel="icon" type="image/x-icon" href="${resourcesPath}/img/favicon.ico">
    <#list properties.stylesCommon?split(' ') as style>
      <link href="${resourcesCommonPath}/${style}" rel="stylesheet" />
    </#list>
    <#list properties.styles?split(' ') as style>
      <link href="${resourcesPath}/${style}" rel="stylesheet" />
    </#list>
  </head>
  <body data-page-id="welcome">
    <div class="pf-v5-c-login">
      <div class="pf-v5-c-login__container">
        <header class="pf-v5-c-login__header">
          <img src="${resourcesPath}/img/firebim-logo.png" alt="FireBIM" class="kc-brand">
        </header>
        <main class="pf-v5-c-login__main">
          <header class="pf-v5-c-login__main-header">
            <h1 class="pf-v5-c-title pf-m-2xl">FireBIM account</h1>
            <p class="pf-v5-c-login__main-header-desc">
              Sign in to manage your profile, password, sessions and linked sign-ins.
            </p>
          </header>
          <div class="pf-v5-c-login__main-body">
            <a class="pf-v5-c-button pf-m-primary pf-m-block" href="/realms/firebim/account/">Sign in</a>
          </div>
        </main>
      </div>
    </div>
  </body>
</html>
