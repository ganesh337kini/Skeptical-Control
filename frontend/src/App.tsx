import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { ThemeProvider } from './contexts/ThemeContext';
import { AuthProvider, useAuth } from './contexts/AuthContext';
import Layout from './components/Layout';
import LoginPage from './pages/LoginPage';
import SignupPage from './pages/SignupPage';
import DashboardPage from './pages/DashboardPage';
import ProjectsPage from './pages/ProjectsPage';
import UploadProjectPage from './pages/UploadProjectPage';
import ProjectDetailsPage from './pages/ProjectDetailsPage';
import ServiceTopologyPage from './pages/ServiceTopologyPage';
import SettingsPage from './pages/SettingsPage';
import { LiveMonitoringPage, FaultInjectionPage, RCAAnalysisPage, ServiceHealthPage, ExperimentTimelinePage } from './pages/Phase2Pages';
import SkepticalControlPage from './pages/SkepticalControlPage';
import Phase4ExperimentsPage from './pages/Phase4ExperimentsPage';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { isAuthenticated } = useAuth();
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/signup" element={<SignupPage />} />
              <Route
                path="/"
                element={
                  <ProtectedRoute>
                    <Layout />
                  </ProtectedRoute>
                }
              >
                <Route index element={<DashboardPage />} />
                <Route path="projects" element={<ProjectsPage />} />
                <Route path="projects/upload" element={<UploadProjectPage />} />
                <Route path="projects/:id" element={<ProjectDetailsPage />} />
                <Route path="projects/:id/topology" element={<ServiceTopologyPage />} />
                <Route path="settings" element={<SettingsPage />} />
                <Route path="monitoring" element={<LiveMonitoringPage />} />
                <Route path="faults" element={<FaultInjectionPage />} />
                <Route path="rca" element={<RCAAnalysisPage />} />
                <Route path="health" element={<ServiceHealthPage />} />
                <Route path="timeline" element={<ExperimentTimelinePage />} />
                <Route path="control" element={<SkepticalControlPage />} />
                <Route path="experiments" element={<Phase4ExperimentsPage />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

export default App;
