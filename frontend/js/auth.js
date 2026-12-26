function readSession(key) {
  return sessionStorage.getItem(key);
}

function writeSession(key, value) {
  sessionStorage.setItem(key, value);
}

function removeSession(key) {
  sessionStorage.removeItem(key);
  localStorage.removeItem(key);
}

['access_token', 'refresh_token', 'current_user', 'demo_user', 'temp_token'].forEach((key) => {
  localStorage.removeItem(key);
});

window.API = window.API || (
  window.location.protocol === 'file:' ||
  ['localhost', '127.0.0.1', '::1'].includes(window.location.hostname)
    ? 'http://127.0.0.1:8000'
    : window.location.origin
);

window.NexaTenant = {
  REGISTRY_KEY: 'nexa_registered_users',

  getRegisteredUsers() {
    try {
      const stored = localStorage.getItem(this.REGISTRY_KEY);
      if (stored) return JSON.parse(stored);
    } catch (e) {}
    return [];
  },

  registerUser(userData) {
    const users = this.getRegisteredUsers();
    const clean = {
      id: userData.id || Date.now(),
      tenant_id: userData.tenant_id,
      company_name: userData.company_name || userData.tenant_id,
      username: userData.username || (userData.email ? userData.email.split('@')[0] : 'Utilisateur'),
      email: userData.email,
      user_type: userData.user_type || 'admin',
      is_active: userData.is_active !== false,
      created_at: new Date().toISOString()
    };
    const existingIndex = users.findIndex(u => u.email && clean.email && u.email.toLowerCase() === clean.email.toLowerCase());
    if (existingIndex >= 0) {
      users[existingIndex] = { ...users[existingIndex], ...clean };
    } else {
      users.push(clean);
    }
    localStorage.setItem(this.REGISTRY_KEY, JSON.stringify(users));
  },

  getCurrentUser() {
    try {
      return JSON.parse(readSession('current_user') || '{}');
    } catch (e) {
      return {};
    }
  },

  getTenantId() {
    const token = readSession('access_token');
    if (token && token.includes('.')) {
      try {
        const payload = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
        if (payload && payload.tenant_id) return payload.tenant_id;
      } catch (e) {}
    }
    const user = this.getCurrentUser();
    if (user && user.tenant_id) return user.tenant_id;

    if (user && user.email) {
      const parts = user.email.split('@');
      if (parts.length > 1) {
        return parts[1].split('.')[0].toLowerCase().replace(/[^a-z0-9]/g, '_');
      }
    }
    return 'entreprise_demo';
  },

  getStorageKey(resource) {
    const tenant = this.getTenantId();
    return `nexa_${tenant}_${resource}`;
  },

  getData(resource, fallback = []) {
    const key = this.getStorageKey(resource);
    const stored = localStorage.getItem(key);
    if (stored !== null) {
      try { return JSON.parse(stored); } catch (e) { return fallback; }
    }
    this.setData(resource, fallback);
    return fallback;
  },

  setData(resource, data) {
    const key = this.getStorageKey(resource);
    localStorage.setItem(key, JSON.stringify(data));
  }
};

// Nettoie d'éventuelles anciennes données de démo avec mots de passe
localStorage.removeItem('nexa_registered_users');

function getToken() {
  return readSession('access_token');
}

function getRefreshToken() {
  return readSession('refresh_token');
}

function saveTokens(access, refresh) {
  writeSession('access_token', access);
  if (refresh) writeSession('refresh_token', refresh);
}

function saveCurrentUser(user) {
  writeSession('current_user', JSON.stringify(user));
}

function clearTokens() {
  ['access_token', 'refresh_token', 'current_user', 'demo_user', 'temp_token'].forEach(removeSession);
}

function redirectToLogin() {
  window.location.href = 'index.html';
}

function guardPage() {
  if (!getToken()) {
    redirectToLogin();
  }
}

async function logout() {
  const token = getToken();
  if (token && !token.startsWith('demo_')) {
    try {
      await fetch(`${API}/auth/logout`, {
        method: 'POST',
        headers: { 'Authorization': 'Bearer ' + token }
      });
    } catch (e) {}
  }
  clearTokens();
  redirectToLogin();
}
const loginForm = document.getElementById('login-form');

// Affichage seulement : le blocage est appliqué par le serveur.
function startLoginCountdown(seconds, box) {
  const button = loginForm.querySelector('[type="submit"]');
  const end = Date.now() + seconds * 1000;
  const tick = () => {
    const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    if (button) button.disabled = left > 0;
    if (box) {
      box.style.display = 'block';
      box.textContent = left > 0
        ? `Trop de tentatives échouées. Réessayez dans ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}.`
        : 'Vous pouvez réessayer.';
    }
    if (left === 0) clearInterval(timer);
  };
  const timer = setInterval(tick, 1000);
  tick();
}

if (loginForm) {
  const notice = sessionStorage.getItem('login_notice');
  const errorMsgBox = document.getElementById('error-msg');
  if (notice && errorMsgBox) {
    errorMsgBox.textContent = notice;
    errorMsgBox.style.display = 'block';
    sessionStorage.removeItem('login_notice');
  }
  loginForm.addEventListener('submit', async (e) => {
    e.preventDefault();

    // Nettoie l'adresse e-mail avant de l'envoyer à l'API.
    const emailInput =
      document.getElementById('email')?.value?.trim().toLowerCase() || '';
    const password =
      document.getElementById('password')?.value || '';
    const errorMsg =
      document.getElementById('error-msg');

    if (!emailInput || !password) {
      if (errorMsg) {
        errorMsg.textContent =
          'Veuillez saisir votre email et votre mot de passe.';
        errorMsg.style.display = 'block';
      }
      return;
    }

    if (errorMsg) {
      errorMsg.style.display = 'none';
    }

    try {
      const formData = new FormData();
      formData.append('username', emailInput);
      formData.append('password', password);

      const response = await fetch(`${API}/auth/login`, {
        method: 'POST',
        body: formData
      });

      const data = await response.json();

      if (!response.ok) {
        if (response.status === 429 && data.detail?.retry_after_seconds) {
          startLoginCountdown(Number(data.detail.retry_after_seconds), errorMsg);
          return;
        }

        const detail =
          typeof data.detail === 'string'
            ? data.detail
            : 'E-mail ou mot de passe incorrect.';

        if (errorMsg) {
          errorMsg.textContent = detail;
          errorMsg.style.display = 'block';
        }
        return;
      }

      if (data.requires_2fa) {
        writeSession('temp_token', data.temp_token);
        window.location.href = '2fa.html';
        return;
      }

      saveTokens(data.access_token, data.refresh_token);

      let tenantId = 'default_tenant';
      let userType = 'admin';

      try {
        const payloadPart = data.access_token
          .split('.')[1]
          .replace(/-/g, '+')
          .replace(/_/g, '/');

        const payload = JSON.parse(atob(payloadPart));
        tenantId = payload.tenant_id || tenantId;
        userType = payload.user_type || userType;
      } catch (error) {
        console.error('Impossible de lire les informations du jeton.', error);
      }

      saveCurrentUser({
        username: emailInput.split('@')[0],
        email: emailInput,
        tenant_id: tenantId,
        user_type: userType,
        company_name: data.company_name || tenantId,
        database_name: data.database_name || null,
        logical_database_name: data.logical_database_name || null,
        environment_code: data.environment_code || null,
        workspace: data.workspace || 'entreprise'
      });

      window.location.href = 'dashboard.html';
    } catch (error) {
      console.error('Erreur de connexion au serveur :', error);

      if (errorMsg) {
        errorMsg.textContent =
          `Impossible de contacter le serveur API (${window.API}). Vérifiez votre connexion ou l'état du backend.`;
        errorMsg.style.display = 'block';
      }
    }
  });
}

const btnLogout = document.getElementById('btn-logout');
if (btnLogout) {
  btnLogout.addEventListener('click', logout);
}
