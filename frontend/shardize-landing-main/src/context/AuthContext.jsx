import { useEffect, useState } from 'react';
import { authApi, getToken, setToken } from '../lib/api';
import { AuthContext } from './useAuth';

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(() => Boolean(getToken()));

  useEffect(() => {
    if (!getToken()) return;

    authApi
      .me()
      .then((data) => setUser(data.user))
      .catch((err) => {
        // Only a rejected token ends the session. If the backend is just
        // unreachable, keep the token so a reload can restore it.
        if (err.status === 401) setToken(null);
      })
      .finally(() => setLoading(false));
  }, []);

  const login = async (username, password) => {
    const data = await authApi.login(username, password);
    setToken(data.token);
    setUser(data.user);
    return data.user;
  };

  const register = async (username, email, password, password2) => {
    return authApi.register(username, email, password, password2);
  };

  const logout = async () => {
    try {
      await authApi.logout();
    } catch {
      // ignore network errors on logout — clear local session regardless
    }
    setToken(null);
    setUser(null);
  };

  const refreshUser = async () => {
    const data = await authApi.me();
    setUser(data.user);
    return data.user;
  };

  return (
    <AuthContext.Provider
      value={{ user, loading, login, register, logout, refreshUser }}
    >
      {children}
    </AuthContext.Provider>
  );
}
